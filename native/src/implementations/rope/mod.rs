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

    /// Each `(line, col)` Position with `col` in `encoding`'s units, or the
    /// first Position that isn't in the text. Each costs O(log n) whatever
    /// the line's length; in any order.
    pub(crate) fn to_units(
        &self,
        positions: &[(u64, u64)],
        encoding: Encoding,
    ) -> Result<Vec<(usize, usize)>, NotInText> {
        let mut lines = LineCache::default();
        positions
            .iter()
            .map(|&(line, col)| {
                let char = self.char_of(line, col).ok_or(NotInText { line, col })?;
                let line = line as usize; // in the text, so it fits
                let start = lines.get(&self.rope, line, encoding).start;
                Ok((line, units_at(&self.rope, char, encoding) - start))
            })
            .collect()
    }

    /// The inverse of `to_units`, forgiving like `kelpye`'s `Text.from_units`:
    /// a column past its line's end is the line's end, one inside a code
    /// point rounds down to its start, and a line past the last is the end
    /// of the text.
    pub(crate) fn from_units(
        &self,
        units: &[(u32, u32)],
        encoding: Encoding,
    ) -> Vec<(usize, usize)> {
        let mut lines = LineCache::default();
        units
            .iter()
            .map(|&(line, col)| {
                let line = line as usize;
                if line >= self.rope.len_lines() {
                    return self.position_of(self.rope.len_chars());
                }
                let info = lines.get(&self.rope, line, encoding);
                let unit = info.start.saturating_add(col as usize).min(info.end);
                (line, char_at(&self.rope, unit, encoding) - info.start_char)
            })
            .collect()
    }

    /// This text with a batch applied (`TextEdit` semantics), sharing every
    /// untouched node with it. Keeps this snapshot's revision: it is derived
    /// text, never a revision of the storage.
    pub(crate) fn applied(&self, edits: &[proto::TextEdit]) -> Result<RopeSnapshot, EditError> {
        let edits_len = edits.len() as u64;
        let _span = tracing::info_span!("native.rope.applied", edits = edits_len).entered();
        Ok(RopeSnapshot {
            revision: self.revision,
            rope: apply_batch(self, edits)?.rope,
        })
    }
}

/// The unit an external column counts (LSP `PositionEncodingKind`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Encoding {
    Utf8,
    Utf16,
    Utf32,
}

impl std::str::FromStr for Encoding {
    type Err = String;

    /// `s` is a `PositionEncoding` value.
    fn from_str(s: &str) -> Result<Self, String> {
        match s {
            "utf-8" => Ok(Self::Utf8),
            "utf-16" => Ok(Self::Utf16),
            "utf-32" => Ok(Self::Utf32),
            _ => Err(format!("unknown position encoding {s:?}")),
        }
    }
}

/// A Position that isn't in the text.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct NotInText {
    pub line: u64,
    pub col: u64,
}

impl std::fmt::Display for NotInText {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "Position({}, {}) is not in the text", self.line, self.col)
    }
}

/// Char offset `char` as a flat offset in `encoding`'s units.
fn units_at(rope: &Rope, char: usize, encoding: Encoding) -> usize {
    match encoding {
        Encoding::Utf8 => rope.char_to_byte(char),
        Encoding::Utf16 => rope.char_to_utf16_cu(char),
        Encoding::Utf32 => char,
    }
}

/// The char holding flat unit offset `unit` (its start, inside a code point).
fn char_at(rope: &Rope, unit: usize, encoding: Encoding) -> usize {
    match encoding {
        Encoding::Utf8 => rope.byte_to_char(unit),
        Encoding::Utf16 => rope.utf16_cu_to_char(unit),
        Encoding::Utf32 => unit,
    }
}

/// A line's bounds: its first char, and its start and end (before any
/// `"\n"`) as flat offsets in one encoding's units.
#[derive(Clone, Copy)]
struct LineUnits {
    start_char: usize,
    start: usize,
    end: usize,
}

/// The last line looked up, since a batch's positions tend to share lines.
#[derive(Default)]
struct LineCache(Option<(usize, LineUnits)>);

impl LineCache {
    fn get(&mut self, rope: &Rope, line: usize, encoding: Encoding) -> LineUnits {
        match self.0 {
            Some((cached, info)) if cached == line => info,
            _ => {
                let start_char = rope.line_to_char(line);
                let l = rope.line(line);
                let end_char = start_char + l.len_chars() - usize::from(ends_with_lf(l));
                let info = LineUnits {
                    start_char,
                    start: units_at(rope, start_char, encoding),
                    end: units_at(rope, end_char, encoding),
                };
                self.0 = Some((line, info));
                info
            }
        }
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
        let Applied {
            rope,
            byte_edits,
            placed,
        } = apply_batch(&old, edits)?;
        let inverse = placed
            .into_iter()
            .map(|p| text_edit(&rope, p.start, p.end, old.rope.slice(p.old).to_string()))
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

/// Where one edit's text landed: `start..end` in the new text, in place of
/// `old` in the old text (char offsets).
struct Placed {
    start: usize,
    end: usize,
    old: std::ops::Range<usize>,
}

struct Applied {
    rope: Rope,
    byte_edits: Vec<ByteEdit>,
    placed: Vec<Placed>,
}

/// `old` with a batch applied (`TextEdit` semantics), on a clone that
/// shares every untouched node with `old`. The one batch application
/// behind both `RopeShared::apply` and `RopeSnapshot::applied`.
fn apply_batch(old: &RopeSnapshot, edits: &[proto::TextEdit]) -> Result<Applied, EditError> {
    let sorted = plan(old, edits)?;
    let mut rope = old.rope.clone();
    let mut byte_edits = Vec::new();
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
        placed.push(Placed {
            start: at,
            end: at + inserted,
            old: e.start..e.end,
        });
        delta += inserted as isize - removed as isize;
        prev_end = at + inserted;
    }
    Ok(Applied {
        rope,
        byte_edits,
        placed,
    })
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

    use super::{Encoding, NotInText, RopeShared};
    use crate::interfaces::text::SharedText;
    use crate::interfaces::text::contract::{self, Subject, edit};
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

    #[test]
    fn units_count_each_encoding_unsorted_and_crlf() {
        // "é€😀" is 2+3+4 UTF-8 bytes and 1+1+2 UTF-16 units; "\r" stays in its line.
        let snap = RopeShared::new("a\r\né€😀b").snapshot();
        let positions = [(1, 4), (0, 2), (1, 3), (1, 0)];
        let utf8 = snap.to_units(&positions, Encoding::Utf8).unwrap();
        assert_eq!(utf8, [(1, 10), (0, 2), (1, 9), (1, 0)]);
        let utf16 = snap.to_units(&positions, Encoding::Utf16).unwrap();
        assert_eq!(utf16, [(1, 5), (0, 2), (1, 4), (1, 0)]);
        for (encoding, units) in [(Encoding::Utf8, utf8), (Encoding::Utf16, utf16)] {
            let units: Vec<_> = units.iter().map(|&(l, c)| (l as u32, c as u32)).collect();
            let back = snap.from_units(&units, encoding);
            let expected = positions.iter().map(|&(l, c)| (l as usize, c as usize));
            assert_eq!(back, expected.collect::<Vec<_>>());
        }
    }

    #[test]
    fn to_units_rejects_a_position_not_in_the_text() {
        let snap = RopeShared::new("ab\r\n").snapshot();
        // The "\r" is a column of line 0, the "\n" isn't.
        assert!(snap.to_units(&[(0, 3)], Encoding::Utf32).is_ok());
        let err = snap.to_units(&[(0, 0), (0, 4)], Encoding::Utf32);
        assert_eq!(err, Err(NotInText { line: 0, col: 4 }));
    }

    #[test]
    fn from_units_clamps_and_rounds_down() {
        let snap = RopeShared::new("😀\nab").snapshot();
        let got = snap.from_units(&[(0, 3), (0, u32::MAX), (5, 0)], Encoding::Utf8);
        assert_eq!(got, [(0, 0), (0, 1), (1, 2)]);
    }

    #[test]
    fn applied_leaves_the_original_and_the_storage_alone() {
        let shared = RopeShared::new("abcd\nx");
        let snap = shared.snapshot();
        let batch = [edit(1, 1, 1, 1, "!"), edit(0, 1, 0, 3, "")];
        let after = snap.applied(&batch).unwrap();
        assert_eq!(after.rope().to_string(), "ad\nx!");
        assert_eq!(snap.rope().to_string(), "abcd\nx");
        assert_eq!(shared.snapshot().rope().to_string(), "abcd\nx");
        assert_eq!(after.revision, snap.revision);
        assert!(snap.applied(&[edit(0, 0, 0, 3, ""), edit(0, 2, 0, 4, "")]).is_err());
    }
}
