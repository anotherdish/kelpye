//! `SharedText` on a ropey `Rope`: the text behind every Buffer.
//!
//! Ropey is built without its default features, so it breaks lines only at
//! LF and CRLF. A CRLF counts as one break that ends after its `"\n"`, so
//! row numbers match kelpye's `"\n"`-only rule, but a row's text is the
//! line minus only its final `"\n"` (its `"\r"` stays). Ropey's char
//! indices are code points, the columns `Position` uses.
//!
//! Each revision is an immutable `Rope` (cloning one is O(1) and shares
//! nodes), so a snapshot is a clone, and readers only wait for the moment
//! a new revision is published, never for a whole batch.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::{Mutex, MutexGuard, RwLock, Weak};

use ropey::Rope;

use crate::interfaces::text::{ByteEdit, EditBatch, EditObserver, Point, SharedText, TextSnapshot};
use crate::proto;

/// A batch the storage refused. Nothing was changed.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum EditError {
    /// A Range is missing a field, has start after end, or isn't in the text.
    InvalidRange(String),
    /// Two ranges overlap (touching ranges don't).
    Overlap,
}

impl std::fmt::Display for EditError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::InvalidRange(why) => write!(f, "invalid range: {why}"),
            Self::Overlap => f.write_str("edit ranges overlap"),
        }
    }
}

#[derive(Clone)]
pub struct RopeSnapshot {
    revision: u64,
    rope: Rope,
}

impl RopeSnapshot {
    /// The rope itself, for the code-point `Text` methods of `RopeText`.
    pub(crate) fn rope(&self) -> &Rope {
        &self.rope
    }

    /// Row `line`'s length in chars, without its `"\n"`. `line` must exist.
    pub(crate) fn line_len(&self, line: usize) -> usize {
        let l = self.rope.line(line);
        l.len_chars() - usize::from(ends_with_lf(l))
    }

    /// The char offset of a Position, or `None` if it isn't in the text.
    pub(crate) fn char_of(&self, line: u64, col: u64) -> Option<usize> {
        let line = usize::try_from(line).ok()?;
        let col = usize::try_from(col).ok()?;
        (line < self.rope.len_lines() && col <= self.line_len(line))
            .then(|| self.rope.line_to_char(line) + col)
    }

    /// The (line, col) of a char offset `<= len_chars`.
    pub(crate) fn position_of(&self, char: usize) -> (usize, usize) {
        position_of(&self.rope, char)
    }
}

fn ends_with_lf(line: ropey::RopeSlice<'_>) -> bool {
    line.len_chars() > 0 && line.char(line.len_chars() - 1) == '\n'
}

fn is_char_boundary(rope: &Rope, byte: usize) -> bool {
    byte == rope.len_bytes() || rope.char_to_byte(rope.byte_to_char(byte)) == byte
}

fn point_of(rope: &Rope, byte: usize) -> Point {
    let row = rope.byte_to_line(byte);
    Point {
        row,
        byte_col: byte - rope.line_to_byte(row),
    }
}

fn position_of(rope: &Rope, char: usize) -> (usize, usize) {
    let line = rope.char_to_line(char);
    (line, char - rope.line_to_char(line))
}

impl TextSnapshot for RopeSnapshot {
    fn revision(&self) -> u64 {
        self.revision
    }

    fn len_bytes(&self) -> usize {
        self.rope.len_bytes()
    }

    fn chunk_from(&self, byte: usize) -> &str {
        if byte >= self.rope.len_bytes() || !is_char_boundary(&self.rope, byte) {
            return "";
        }
        let (chunk, chunk_start, _, _) = self.rope.chunk_at_byte(byte);
        &chunk[byte - chunk_start..]
    }

    fn byte_to_position(&self, byte: usize) -> Option<Point> {
        (byte <= self.rope.len_bytes() && is_char_boundary(&self.rope, byte))
            .then(|| point_of(&self.rope, byte))
    }

    fn position_to_byte(&self, point: Point) -> Option<usize> {
        if point.row >= self.rope.len_lines() {
            return None;
        }
        let start = self.rope.line_to_byte(point.row);
        let line = self.rope.line(point.row);
        let len = line.len_bytes() - usize::from(ends_with_lf(line));
        let byte = start + point.byte_col;
        (point.byte_col <= len && is_char_boundary(&self.rope, byte)).then_some(byte)
    }
}

pub struct RopeShared {
    /// The latest revision. Replaced, never mutated, while `writer` is held.
    current: RwLock<RopeSnapshot>,
    /// Held for a whole apply; owns the observers.
    writer: Mutex<Vec<Weak<dyn EditObserver>>>,
}

impl RopeShared {
    pub fn new(text: &str) -> Self {
        Self {
            current: RwLock::new(RopeSnapshot {
                revision: 0,
                rope: Rope::from_str(text),
            }),
            writer: Mutex::new(Vec::new()),
        }
    }

    /// Applies one batch with `TextEdit` semantics (see
    /// `kelpye.interfaces.text.text.TextEdit`) and returns its inverse, whose
    /// ranges refer to the new text. Publishes one revision and calls each
    /// live observer with the batch as sequential `ByteEdit`s; an empty batch
    /// does neither.
    pub fn apply(&self, edits: &[proto::TextEdit]) -> Result<Vec<proto::TextEdit>, EditError> {
        let _span = tracing::info_span!("native.rope.apply", edits = edits.len() as u64).entered();
        let mut observers = self.writer();
        let old = self.snapshot();
        let sorted = plan(&old, edits)?;

        let mut rope = old.rope.clone();
        let mut byte_edits = Vec::new();
        // Where each edit's text lands in the new text, in chars.
        let mut placed = Vec::with_capacity(sorted.len());
        let mut delta: isize = 0;
        let mut prev_end = 0;
        for e in &sorted {
            // Same-start edits apply in list order, so one starting where a
            // replacement started lands after the replacement's text.
            let at = (e.start.saturating_add_signed(delta)).max(prev_end);
            let removed = e.end - e.start;
            let inserted = e.text.chars().count();
            if removed > 0 || !e.text.is_empty() {
                let start_byte = rope.char_to_byte(at);
                let old_end_byte = rope.char_to_byte(at + removed);
                let start = point_of(&rope, start_byte);
                let old_end = point_of(&rope, old_end_byte);
                rope.remove(at..at + removed);
                rope.insert(at, e.text);
                let new_end_byte = start_byte + e.text.len();
                byte_edits.push(ByteEdit {
                    start_byte,
                    old_end_byte,
                    new_end_byte,
                    start,
                    old_end,
                    new_end: point_of(&rope, new_end_byte),
                });
            }
            placed.push((
                at,
                at + inserted,
                old.rope.slice(e.start..e.end).to_string(),
            ));
            delta += inserted as isize - removed as isize;
            prev_end = at + inserted;
        }

        let inverse = placed
            .into_iter()
            .map(|(start, end, text)| text_edit(&rope, start, end, text))
            .collect();
        if byte_edits.is_empty() {
            return Ok(inverse);
        }
        let revision = old.revision + 1;
        *self.current.write().unwrap_or_else(|e| e.into_inner()) = RopeSnapshot { revision, rope };
        let batch = EditBatch {
            revision,
            edits: &byte_edits,
        };
        observers.retain(|weak| {
            let Some(observer) = weak.upgrade() else {
                return false;
            };
            catch_unwind(AssertUnwindSafe(|| observer.on_apply(&batch))).is_ok()
        });
        Ok(inverse)
    }

    fn writer(&self) -> MutexGuard<'_, Vec<Weak<dyn EditObserver>>> {
        self.writer.lock().unwrap_or_else(|e| e.into_inner())
    }
}

/// One edit of a batch in old-text char offsets.
struct Planned<'a> {
    start: usize,
    end: usize,
    text: &'a str,
}

/// Validates a batch against `old` and returns it sorted by start (stable,
/// so same-start edits keep list order). Mirrors the overlap rule of
/// `TextEdit`: an empty range may touch or start at a non-empty one.
fn plan<'a>(
    old: &RopeSnapshot,
    edits: &'a [proto::TextEdit],
) -> Result<Vec<Planned<'a>>, EditError> {
    let mut out = Vec::with_capacity(edits.len());
    for e in edits {
        let invalid = |why: &str| EditError::InvalidRange(why.to_owned());
        let range = e.range.as_ref().ok_or_else(|| invalid("missing range"))?;
        let at = |p: Option<proto::Position>| {
            let p = p.ok_or_else(|| invalid("missing position"))?;
            old.char_of(p.line.into(), p.col.into()).ok_or_else(|| {
                EditError::InvalidRange(format!("{}:{} is not in the text", p.line, p.col))
            })
        };
        let (start, end) = (at(range.start)?, at(range.end)?);
        if start > end {
            return Err(invalid("start is after end"));
        }
        out.push(Planned {
            start,
            end,
            text: &e.text,
        });
    }
    out.sort_by_key(|p| p.start);
    let mut last: Option<(usize, usize)> = None; // the latest non-empty range
    for p in &out {
        let empty = p.start == p.end;
        if let Some((ls, le)) = last {
            let overlaps = if empty {
                ls < p.start && p.start < le
            } else {
                le > p.start
            };
            if overlaps {
                return Err(EditError::Overlap);
            }
        }
        if !empty {
            last = Some((p.start, p.end));
        }
    }
    Ok(out)
}

fn text_edit(rope: &Rope, start: usize, end: usize, text: String) -> proto::TextEdit {
    let pos = |char| {
        let (line, col) = position_of(rope, char);
        // A rope's lines and columns fit u32 for any text below 4 GiB.
        Some(proto::Position {
            line: u32::try_from(line).unwrap_or(u32::MAX),
            col: u32::try_from(col).unwrap_or(u32::MAX),
        })
    };
    proto::TextEdit {
        range: Some(proto::Range {
            start: pos(start),
            end: pos(end),
        }),
        text,
    }
}

impl SharedText for RopeShared {
    type Snapshot = RopeSnapshot;

    fn snapshot(&self) -> RopeSnapshot {
        self.current
            .read()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }

    fn subscribe(&self, observer: Weak<dyn EditObserver>) -> RopeSnapshot {
        let mut observers = self.writer();
        observers.retain(|o| o.strong_count() > 0);
        observers.push(observer);
        self.snapshot()
    }
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use super::RopeShared;
    use crate::interfaces::text::contract::{self, Subject};
    use crate::proto;

    impl Subject for RopeShared {
        fn with_text(text: &str) -> Arc<Self> {
            Arc::new(RopeShared::new(text))
        }

        fn apply(&self, edits: &[proto::TextEdit]) {
            RopeShared::apply(self, edits).expect("valid batch");
        }
    }

    #[test]
    fn byte_edits_replay_to_new_text() {
        contract::byte_edits_replay_to_new_text::<RopeShared>();
    }

    #[test]
    fn subscribe_is_atomic() {
        contract::subscribe_is_atomic::<RopeShared>();
    }

    #[test]
    fn dropped_observer_is_unsubscribed() {
        contract::dropped_observer_is_unsubscribed::<RopeShared>();
    }

    #[test]
    fn chunks_join_to_full_text() {
        contract::chunks_join_to_full_text::<RopeShared>();
    }

    #[test]
    fn lone_cr_is_not_a_line_break() {
        contract::lone_cr_is_not_a_line_break::<RopeShared>();
    }

    #[test]
    fn positions_round_trip() {
        contract::positions_round_trip::<RopeShared>();
    }

    #[test]
    fn snapshots_are_immutable_and_empty_batches_are_not_revisions() {
        contract::snapshots_are_immutable_and_empty_batches_are_not_revisions::<RopeShared>();
    }

    #[test]
    fn no_op_edits_have_no_byte_edit() {
        contract::no_op_edits_have_no_byte_edit::<RopeShared>();
    }

    #[test]
    fn panicking_observer_is_unsubscribed() {
        contract::panicking_observer_is_unsubscribed::<RopeShared>();
    }
}
