//! Buffer text as Rust engines see it: shared, versioned and in bytes.
//!
//! The Python core edits a Buffer through `RopeStorage` (code points,
//! `Position`/`TextEdit`). A Rust consumer, such as a parser, gets the same
//! text here as an `Arc<impl SharedText>` (`RopeStorage::shared`), reads it
//! through immutable snapshots and follows edits as byte ranges, the form
//! tree-sitter's `InputEdit` takes.
//!
//! Text rules are kelpye's: only `"\n"` breaks a line, so a lone `"\r"` and
//! the `"\r"` of a `"\r\n"` are ordinary bytes of their row.
//!
//! Secret input never enters native storage: a masked Buffer's
//! `MaskedStorage` (Python) holds its plaintext as a Python `str`, and only
//! its `*` mask may be a `RopeStorage`, so no Rust consumer can read it.
//!
//! A no-op edit is one with an empty range and empty text. A batch is
//! non-empty when at least one of its edits isn't a no-op.

use std::sync::Weak;

/// A place in the text: a 0-based row and a byte offset within that row.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Point {
    pub row: usize,
    pub byte_col: usize,
}

/// One edit of a batch, in bytes and Points.
///
/// The edits of a batch are sequential: each one's coordinates refer to the
/// text left by the edit before it (the first refers to the text before the
/// batch). Replaying them in order on the old text, each replacing
/// `start_byte..old_end_byte` with `new_end_byte - start_byte` bytes, gives
/// the new text, so feeding them to `Tree::edit` one by one is correct.
/// `start`/`old_end` are Points in the text before this edit, `new_end` a
/// Point in the text after it. Every offset is on a char boundary.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct ByteEdit {
    pub start_byte: usize,
    pub old_end_byte: usize,
    pub new_end_byte: usize,
    pub start: Point,
    pub old_end: Point,
    pub new_end: Point,
}

/// The edits that took the text from revision `revision - 1` to `revision`:
/// never empty, and no-op edits are left out (they have no `ByteEdit`).
#[derive(Clone, Copy, Debug)]
pub struct EditBatch<'a> {
    pub revision: u64,
    pub edits: &'a [ByteEdit],
}

/// Follows a `SharedText`'s edits.
///
/// `on_apply` is called once per revision, in revision order, on the thread
/// that applied the batch, after the new revision is visible to
/// `SharedText::snapshot` and while the writer lock is still held, so no
/// later batch can be applied until it returns. Because of that lock it may
/// only record what it needs (copy the edits, bump a counter, wake a worker):
/// it must not call Python, block, or call back into the `SharedText`.
///
/// An `on_apply` that panics is unsubscribed: the panic doesn't reach the
/// writer, the revision still commits, and other observers and later
/// batches carry on.
pub trait EditObserver: Send + Sync {
    fn on_apply(&self, batch: &EditBatch<'_>);
}

/// An immutable revision of the text. Cheap to clone and to hold; later
/// edits never change it.
pub trait TextSnapshot: Clone + Send + Sync + 'static {
    /// 0 for the text a storage was created with; each applied non-empty
    /// batch adds 1. An empty batch, or one of only no-op edits, changes
    /// nothing and makes no revision and no `on_apply`.
    fn revision(&self) -> u64;

    fn len_bytes(&self) -> usize;

    /// The text from `byte` to the end of the internal chunk holding it:
    /// never empty before the end, `""` at or past `len_bytes`. Reading
    /// `chunk_from(0)`, then from the byte after it, and so on, yields the
    /// whole text (the shape tree-sitter's `parse_with` callback wants).
    /// `byte` must be a char boundary; otherwise the result is `""`.
    fn chunk_from(&self, byte: usize) -> &str;

    /// `None` if `byte` is past `len_bytes` or not a char boundary.
    /// `len_bytes` is the end of the last row.
    fn byte_to_position(&self, byte: usize) -> Option<Point>;

    /// `None` if the row doesn't exist, or `byte_col` is past the end of
    /// its row (before its `"\n"`) or not a char boundary.
    fn position_to_byte(&self, point: Point) -> Option<usize>;
}

/// Buffer text shared between the Python core and Rust consumers.
/// Owned as an `Arc`; the Python `RopeStorage` is its only writer.
///
/// Readers never wait for a whole batch to be applied and only ever see
/// complete revisions.
pub trait SharedText: Send + Sync {
    type Snapshot: TextSnapshot;

    /// The latest revision.
    fn snapshot(&self) -> Self::Snapshot;

    /// Starts calling `observer` for every later batch, and returns the
    /// revision that the first `on_apply` continues from (its batch has
    /// revision `snapshot.revision() + 1`), atomically: no revision is missed
    /// or seen twice. Only a `Weak` is held, so dropping the observer
    /// unsubscribes it.
    fn subscribe(&self, observer: Weak<dyn EditObserver>) -> Self::Snapshot;
}

/// Interface contract tests. An implementation runs them by implementing
/// `Subject` and calling each `pub(crate) fn` from its own `#[test]`.
#[cfg(test)]
pub(crate) mod contract {
    use super::*;
    use crate::proto;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::{Arc, Mutex};

    /// What the contract needs beyond `SharedText`: make one, and edit it
    /// the way the Python core does.
    pub(crate) trait Subject: SharedText + Sized + 'static {
        fn with_text(text: &str) -> Arc<Self>;
        /// One batch with `TextEdit` semantics (pre-batch coordinates, in
        /// code points). Panics if the batch is invalid.
        fn apply(&self, edits: &[proto::TextEdit]);
    }

    pub(crate) fn edit(sl: u32, sc: u32, el: u32, ec: u32, text: &str) -> proto::TextEdit {
        let p = |line, col| Some(proto::Position { line, col });
        proto::TextEdit {
            range: Some(proto::Range {
                start: p(sl, sc),
                end: p(el, ec),
            }),
            text: text.into(),
        }
    }

    fn text_of(s: &impl TextSnapshot) -> String {
        let mut out = String::new();
        while out.len() < s.len_bytes() {
            let chunk = s.chunk_from(out.len());
            assert!(!chunk.is_empty(), "empty chunk before the end");
            out.push_str(chunk);
        }
        assert_eq!(s.chunk_from(out.len()), "");
        out
    }

    fn observe(rec: &Arc<Recorder>) -> Weak<dyn EditObserver> {
        let rec: Arc<dyn EditObserver> = rec.clone();
        Arc::downgrade(&rec)
    }

    #[derive(Default)]
    struct Recorder {
        batches: Mutex<Vec<(u64, Vec<ByteEdit>)>>,
        dropped: Option<Arc<AtomicBool>>,
    }

    impl EditObserver for Recorder {
        fn on_apply(&self, batch: &EditBatch<'_>) {
            self.batches
                .lock()
                .unwrap()
                .push((batch.revision, batch.edits.to_vec()));
        }
    }

    impl Drop for Recorder {
        fn drop(&mut self) {
            if let Some(flag) = &self.dropped {
                flag.store(true, Ordering::SeqCst);
            }
        }
    }

    fn point_in(text: &[u8], byte: usize) -> Point {
        let before = &text[..byte];
        let row_start = before
            .iter()
            .rposition(|&b| b == b'\n')
            .map_or(0, |i| i + 1);
        Point {
            row: before.iter().filter(|&&b| b == b'\n').count(),
            byte_col: byte - row_start,
        }
    }

    /// Replays `edits` on `old` and checks they produce `new`, with every
    /// Point matching its text. Inserted bytes are unknown until the end, so
    /// they are tracked by (edit, offset) and read back from `new`.
    fn check_replay(old: &str, edits: &[ByteEdit], new: &str) {
        #[derive(Clone, Copy)]
        enum Cell {
            Known(u8),
            Inserted(usize, usize),
        }
        let mut texts = vec![old.bytes().map(Cell::Known).collect::<Vec<_>>()];
        for (i, e) in edits.iter().enumerate() {
            let mut t = texts.last().unwrap().clone();
            assert!(
                e.start_byte <= e.old_end_byte && e.old_end_byte <= t.len(),
                "edit {i} out of range"
            );
            assert!(
                e.start_byte <= e.new_end_byte,
                "edit {i} ends before it starts"
            );
            t.splice(
                e.start_byte..e.old_end_byte,
                (0..e.new_end_byte - e.start_byte).map(|k| Cell::Inserted(i, k)),
            );
            texts.push(t);
        }
        let last = texts.last().unwrap();
        assert_eq!(last.len(), new.len(), "replayed length differs");
        let mut fill: Vec<Vec<Option<u8>>> = edits
            .iter()
            .map(|e| vec![None; e.new_end_byte - e.start_byte])
            .collect();
        for (cell, &b) in last.iter().zip(new.as_bytes()) {
            match *cell {
                Cell::Known(k) => assert_eq!(k, b, "replayed text differs from the new text"),
                Cell::Inserted(i, k) => fill[i][k] = Some(b),
            }
        }
        let concrete: Vec<Vec<u8>> = texts
            .iter()
            .map(|t| {
                t.iter()
                    .map(|c| match *c {
                        Cell::Known(b) => b,
                        Cell::Inserted(i, k) => {
                            fill[i][k].expect("a batch overwrote its own insertion")
                        }
                    })
                    .collect()
            })
            .collect();
        for (i, e) in edits.iter().enumerate() {
            let (before, after) = (&concrete[i], &concrete[i + 1]);
            std::str::from_utf8(after).expect("an edit split a char");
            assert_eq!(e.start, point_in(before, e.start_byte), "edit {i} start");
            assert_eq!(
                e.old_end,
                point_in(before, e.old_end_byte),
                "edit {i} old_end"
            );
            assert_eq!(
                e.new_end,
                point_in(after, e.new_end_byte),
                "edit {i} new_end"
            );
        }
    }

    /// Replaying a batch's ByteEdits in order reproduces the new text, with
    /// multibyte chars, multi-line edits and same-start inserts.
    pub(crate) fn byte_edits_replay_to_new_text<S: Subject>() {
        let cases: &[(&str, Vec<proto::TextEdit>, &str)] = &[
            (
                "héllo wörld",
                vec![edit(0, 1, 0, 2, "e"), edit(0, 7, 0, 8, "o")],
                "hello world",
            ),
            (
                "a😀b\ncé\nd",
                vec![edit(0, 1, 1, 1, "X\nY"), edit(2, 0, 2, 1, "")],
                "aX\nYé\n",
            ),
            (
                "ab",
                vec![edit(0, 1, 0, 1, "x"), edit(0, 1, 0, 1, "😀")],
                "ax😀b",
            ),
            (
                "abc",
                vec![edit(0, 3, 0, 3, "\n"), edit(0, 0, 0, 0, "é\n")],
                "é\nabc\n",
            ),
            (
                "x\r\ny",
                vec![edit(0, 1, 0, 2, "ü"), edit(1, 0, 1, 1, "\r")],
                "xü\n\r",
            ),
        ];
        for (old, batch, expected) in cases {
            let subject = S::with_text(old);
            let rec = Arc::new(Recorder::default());
            let base = subject.subscribe(observe(&rec));
            subject.apply(batch);
            let now = subject.snapshot();
            assert_eq!(text_of(&now), *expected);
            assert_eq!(now.revision(), base.revision() + 1);
            let batches = rec.batches.lock().unwrap();
            let [(revision, edits)] = &batches[..] else {
                panic!("expected one batch, got {}", batches.len())
            };
            assert_eq!(*revision, now.revision());
            check_replay(old, edits, expected);
        }
    }

    /// A subscriber that joins while another thread is editing sees every
    /// revision after its snapshot exactly once, in order.
    pub(crate) fn subscribe_is_atomic<S: Subject>() {
        const EDITS: u64 = 500;
        let subject = S::with_text("");
        let writer = {
            let subject = subject.clone();
            std::thread::spawn(move || {
                for _ in 0..EDITS {
                    subject.apply(&[edit(0, 0, 0, 0, "é")]);
                }
            })
        };
        while subject.snapshot().revision() < 10 {
            std::thread::yield_now();
        }
        let rec = Arc::new(Recorder::default());
        let base = subject.subscribe(observe(&rec));
        writer.join().unwrap();
        let end = subject.snapshot();
        assert_eq!(end.revision(), EDITS);
        let revisions: Vec<u64> = rec
            .batches
            .lock()
            .unwrap()
            .iter()
            .map(|(r, _)| *r)
            .collect();
        assert_eq!(
            revisions,
            (base.revision() + 1..=end.revision()).collect::<Vec<_>>()
        );
        assert_eq!(text_of(&base).len() + 2 * revisions.len(), end.len_bytes());
    }

    /// Dropping an observer unsubscribes it: the text never keeps it alive,
    /// and edits and other observers carry on.
    pub(crate) fn dropped_observer_is_unsubscribed<S: Subject>() {
        let subject = S::with_text("ab");
        let dropped = Arc::new(AtomicBool::new(false));
        let gone = Arc::new(Recorder {
            batches: Mutex::default(),
            dropped: Some(dropped.clone()),
        });
        subject.subscribe(observe(&gone));
        drop(gone);
        assert!(
            dropped.load(Ordering::SeqCst),
            "the text kept a dropped observer alive"
        );
        subject.apply(&[edit(0, 0, 0, 0, "x")]);
        let kept = Arc::new(Recorder::default());
        subject.subscribe(observe(&kept));
        subject.apply(&[edit(0, 0, 0, 0, "y")]);
        assert_eq!(kept.batches.lock().unwrap().len(), 1);
        assert_eq!(text_of(&subject.snapshot()), "yxab");
    }

    /// Chunks from any char boundary are suffixes of the text from there,
    /// and walking them yields the whole text, even for a large text.
    pub(crate) fn chunks_join_to_full_text<S: Subject>() {
        let text: String = (0..20_000)
            .map(|i| ["a", "é", "😀", "\n", "\r"][i % 5])
            .collect();
        let snap = S::with_text(&text).snapshot();
        assert_eq!(text_of(&snap), text);
        for byte in (0..=text.len())
            .filter(|&b| text.is_char_boundary(b))
            .step_by(97)
        {
            assert!(text[byte..].starts_with(snap.chunk_from(byte)));
        }
        assert_eq!(snap.chunk_from(text.len() + 1), "");
        assert_eq!(
            snap.chunk_from(text.find('é').unwrap() + 1),
            "",
            "not a char boundary"
        );
    }

    /// Only "\n" ends a row: a lone "\r" and the "\r" of "\r\n" belong to it.
    pub(crate) fn lone_cr_is_not_a_line_break<S: Subject>() {
        let snap = S::with_text("a\rb\nc").snapshot();
        assert_eq!(
            snap.byte_to_position(2),
            Some(Point {
                row: 0,
                byte_col: 2
            })
        );
        assert_eq!(
            snap.byte_to_position(4),
            Some(Point {
                row: 1,
                byte_col: 0
            })
        );
        assert_eq!(
            snap.position_to_byte(Point {
                row: 0,
                byte_col: 3
            }),
            Some(3)
        );
        assert_eq!(
            snap.position_to_byte(Point {
                row: 1,
                byte_col: 0
            }),
            Some(4)
        );

        let crlf = S::with_text("a\r\nb").snapshot();
        assert_eq!(
            crlf.byte_to_position(2),
            Some(Point {
                row: 0,
                byte_col: 2
            })
        );
        assert_eq!(
            crlf.byte_to_position(3),
            Some(Point {
                row: 1,
                byte_col: 0
            })
        );
        assert_eq!(
            crlf.position_to_byte(Point {
                row: 0,
                byte_col: 2
            }),
            Some(2)
        );
        assert_eq!(
            crlf.position_to_byte(Point {
                row: 0,
                byte_col: 3
            }),
            None
        );
    }

    /// Positions round-trip; invalid ones are None, never a panic.
    pub(crate) fn positions_round_trip<S: Subject>() {
        let text = "é😀\n\nab";
        let snap = S::with_text(text).snapshot();
        for byte in (0..=text.len()).filter(|&b| text.is_char_boundary(b)) {
            let point = snap.byte_to_position(byte).unwrap();
            assert_eq!(point, point_in(text.as_bytes(), byte));
            assert_eq!(snap.position_to_byte(point), Some(byte));
        }
        assert_eq!(snap.byte_to_position(1), None, "inside é");
        assert_eq!(snap.byte_to_position(text.len() + 1), None);
        assert_eq!(
            snap.position_to_byte(Point {
                row: 0,
                byte_col: 1
            }),
            None
        );
        assert_eq!(
            snap.position_to_byte(Point {
                row: 3,
                byte_col: 0
            }),
            None
        );
    }

    /// A snapshot never changes; an empty batch, or one of only no-op
    /// edits, makes no revision and no `on_apply`.
    pub(crate) fn snapshots_are_immutable_and_empty_batches_are_not_revisions<S: Subject>() {
        let subject = S::with_text("abc");
        let first = subject.snapshot();
        let rec = Arc::new(Recorder::default());
        subject.subscribe(observe(&rec));
        subject.apply(&[]);
        subject.apply(&[edit(0, 1, 0, 1, "")]);
        subject.apply(&[edit(0, 0, 0, 0, ""), edit(0, 3, 0, 3, "")]);
        assert_eq!(subject.snapshot().revision(), first.revision());
        assert!(rec.batches.lock().unwrap().is_empty());
        subject.apply(&[edit(0, 0, 0, 3, "z")]);
        assert_eq!((first.revision(), text_of(&first).as_str()), (0, "abc"));
        assert_eq!(subject.snapshot().revision(), 1);
    }

    /// A no-op edit in a batch with real ones has no `ByteEdit`.
    pub(crate) fn no_op_edits_have_no_byte_edit<S: Subject>() {
        let subject = S::with_text("abc");
        let rec = Arc::new(Recorder::default());
        subject.subscribe(observe(&rec));
        subject.apply(&[
            edit(0, 0, 0, 0, ""),
            edit(0, 1, 0, 2, "x"),
            edit(0, 3, 0, 3, ""),
        ]);
        let batches = rec.batches.lock().unwrap();
        let [(1, edits)] = &batches[..] else {
            panic!("expected one batch at revision 1")
        };
        assert_eq!(edits.len(), 1);
        check_replay("abc", edits, "axc");
    }

    struct Panicker {
        calls: Mutex<u32>,
    }

    impl EditObserver for Panicker {
        fn on_apply(&self, _batch: &EditBatch<'_>) {
            *self.calls.lock().unwrap() += 1;
            panic!("observer failed");
        }
    }

    /// A panicking observer is unsubscribed; the revision commits and
    /// other observers and later batches carry on.
    pub(crate) fn panicking_observer_is_unsubscribed<S: Subject>() {
        let subject = S::with_text("ab");
        let bad = Arc::new(Panicker {
            calls: Mutex::new(0),
        });
        let bad_dyn: Arc<dyn EditObserver> = bad.clone();
        subject.subscribe(Arc::downgrade(&bad_dyn));
        let rec = Arc::new(Recorder::default());
        subject.subscribe(observe(&rec));
        subject.apply(&[edit(0, 0, 0, 0, "x")]);
        subject.apply(&[edit(0, 0, 0, 0, "y")]);
        assert_eq!(text_of(&subject.snapshot()), "yxab");
        assert_eq!(subject.snapshot().revision(), 2);
        assert_eq!(
            *bad.calls.lock().unwrap(),
            1,
            "called again after panicking"
        );
        let revisions: Vec<u64> = rec
            .batches
            .lock()
            .unwrap()
            .iter()
            .map(|(r, _)| *r)
            .collect();
        assert_eq!(revisions, vec![1, 2]);
    }
}
