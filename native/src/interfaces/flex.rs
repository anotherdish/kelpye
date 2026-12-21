//! Flex layout: a tree of CSS flex Containers laid out on the Cell grid.
//!
//! The Python core's `geometry` flattens the Layout's Container tree into
//! `FlexNode`s and reads back one `CellRect` per node. Every node behaves as
//! a CSS flex item with `min-width: 0; min-height: 0`, so any node, a nested
//! split included, can shrink to nothing; and every split stretches its
//! children across its cross axis.

/// The main axis of a split.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Direction {
    /// Children side by side (a SPLIT_H Container).
    Row,
    /// Children one above the other (a SPLIT_V Container).
    Column,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum NodeKind {
    Leaf,
    /// `gap` Cells between neighbouring children along `direction`.
    Split {
        direction: Direction,
        gap: u16,
    },
}

/// A node's size along its parent's main axis: CSS `flex: grow shrink
/// basis`, `basis` in Cells. Ignored on the root.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct FlexItem {
    pub grow: f32,
    pub shrink: f32,
    pub basis: u16,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct FlexNode {
    /// `None` only for node 0, the root.
    pub parent: Option<usize>,
    pub kind: NodeKind,
    pub item: FlexItem,
}

/// A rectangle in Cells, relative to the root's top-left corner.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub struct CellRect {
    pub top: u16,
    pub left: u16,
    pub width: u16,
    pub height: u16,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum FlexError {
    /// No nodes.
    Empty,
    /// Node `0` has a parent, another node has none, or a node's parent is
    /// not an earlier `Split`.
    BadParent(usize),
    /// A grow or shrink at this node is not finite or is negative.
    BadValue(usize),
    /// The engine failed; nothing was laid out.
    Internal,
}

/// Lays out a flex tree.
///
/// `nodes` is in preorder: each parent comes before its children, and
/// siblings are in child order. The root fills `width` x `height` at
/// (0, 0). Returns one `CellRect` per node, in the same order:
///
/// - The children of a split tile it: along its main axis they follow one
///   another in child order with exactly `gap` Cells between neighbours,
///   and each spans its whole cross axis. When the bases fit, the children
///   and gaps fill the main axis exactly, in whole Cells, with no overlap.
/// - Free space goes to children by `grow`, missing space is taken by
///   `shrink` weighted by `basis`, as CSS flexbox, then rounded to Cells.
/// - When fixed children and gaps cannot fit, the overflow is cut off:
///   every rect lies inside its parent's (it may have zero width or height).
/// - The same input always gives the same output.
pub trait FlexLayout {
    fn layout(
        &self,
        nodes: &[FlexNode],
        width: u16,
        height: u16,
    ) -> Result<Vec<CellRect>, FlexError>;
}

/// Interface contract tests. An implementation runs them by implementing
/// `Subject` and calling each `pub(crate) fn` from its own `#[test]`.
#[cfg(test)]
pub(crate) mod contract {
    use super::*;

    pub(crate) trait Subject: FlexLayout + Sized {
        fn new() -> Self;
    }

    const RATIO: FlexItem = FlexItem {
        grow: 1.0,
        shrink: 1.0,
        basis: 0,
    };

    fn fixed(cells: u16) -> FlexItem {
        FlexItem {
            grow: 0.0,
            shrink: 0.0,
            basis: cells,
        }
    }

    fn grow(g: f32) -> FlexItem {
        FlexItem { grow: g, ..RATIO }
    }

    fn split(parent: Option<usize>, direction: Direction, gap: u16, item: FlexItem) -> FlexNode {
        FlexNode {
            parent,
            kind: NodeKind::Split { direction, gap },
            item,
        }
    }

    fn leaf(parent: usize, item: FlexItem) -> FlexNode {
        FlexNode {
            parent: Some(parent),
            kind: NodeKind::Leaf,
            item,
        }
    }

    fn rect(top: u16, left: u16, width: u16, height: u16) -> CellRect {
        CellRect {
            top,
            left,
            width,
            height,
        }
    }

    fn run<S: Subject>(nodes: &[FlexNode], width: u16, height: u16) -> Vec<CellRect> {
        let out = S::new().layout(nodes, width, height).expect("valid tree");
        assert_eq!(out.len(), nodes.len());
        out
    }

    fn inside(child: CellRect, parent: CellRect) -> bool {
        child.top >= parent.top
            && child.left >= parent.left
            && u32::from(child.top) + u32::from(child.height)
                <= u32::from(parent.top) + u32::from(parent.height)
            && u32::from(child.left) + u32::from(child.width)
                <= u32::from(parent.left) + u32::from(parent.width)
    }

    pub(crate) fn the_root_fills_the_size<S: Subject>() {
        let nodes = [split(None, Direction::Row, 0, RATIO)];
        assert_eq!(run::<S>(&nodes, 80, 23), vec![rect(0, 0, 80, 23)]);
    }

    pub(crate) fn equal_grows_split_evenly_with_gaps<S: Subject>() {
        let nodes = [
            split(None, Direction::Row, 1, RATIO),
            leaf(0, RATIO),
            leaf(0, RATIO),
        ];
        let out = run::<S>(&nodes, 81, 10);
        assert_eq!(out[1], rect(0, 0, 40, 10));
        assert_eq!(out[2], rect(0, 41, 40, 10));
    }

    pub(crate) fn grows_are_ratios_at_any_size<S: Subject>() {
        let nodes = [
            split(None, Direction::Row, 0, RATIO),
            leaf(0, grow(0.25)),
            leaf(0, grow(0.75)),
        ];
        for width in [40u16, 80, 100, 200, 1024] {
            let out = run::<S>(&nodes, width, 5);
            let a = f32::from(out[1].width);
            assert!(
                (a - f32::from(width) * 0.25).abs() <= 1.0,
                "width {width}: {out:?}"
            );
            assert_eq!(out[1].width + out[2].width, width);
        }
    }

    pub(crate) fn a_fixed_child_keeps_its_cells_while_space_allows<S: Subject>() {
        let nodes = [
            split(None, Direction::Column, 0, RATIO),
            leaf(0, fixed(1)),
            leaf(0, RATIO),
        ];
        for height in [2u16, 23, 100] {
            let out = run::<S>(&nodes, 80, height);
            assert_eq!(out[1], rect(0, 0, 80, 1));
            assert_eq!(out[2], rect(1, 0, 80, height - 1));
        }
    }

    pub(crate) fn rects_are_absolute<S: Subject>() {
        // Row [a, Column [b, c]]
        let nodes = [
            split(None, Direction::Row, 0, RATIO),
            leaf(0, RATIO),
            split(Some(0), Direction::Column, 0, RATIO),
            leaf(2, RATIO),
            leaf(2, RATIO),
        ];
        let out = run::<S>(&nodes, 80, 20);
        assert_eq!(out[2], rect(0, 40, 40, 20));
        assert_eq!(out[3], rect(0, 40, 40, 10));
        assert_eq!(out[4], rect(10, 40, 40, 10));
    }

    pub(crate) fn a_nested_split_shrinks_below_its_gaps_and_bars<S: Subject>() {
        // Row [a (fixed 9), Column gap 2 [bar (fixed 1), b, c]] in 10 x 3: the
        // Column gets 1 column, and its 1 + 2 + 2 rows of content don't stop
        // it shrinking or push `a` out.
        let nodes = [
            split(None, Direction::Row, 0, RATIO),
            leaf(0, fixed(9)),
            split(Some(0), Direction::Column, 2, RATIO),
            leaf(2, fixed(1)),
            leaf(2, RATIO),
            leaf(2, RATIO),
        ];
        let out = run::<S>(&nodes, 10, 3);
        assert_eq!(out[1], rect(0, 0, 9, 3));
        assert_eq!(out[2], rect(0, 9, 1, 3));
        for i in 3..6 {
            assert!(inside(out[i], out[2]), "node {i}: {out:?}");
        }
    }

    pub(crate) fn overflow_is_clipped_to_the_parent<S: Subject>() {
        let nodes = [
            split(None, Direction::Row, 3, RATIO),
            leaf(0, fixed(5)),
            leaf(0, fixed(5)),
            leaf(0, RATIO),
        ];
        let out = run::<S>(&nodes, 6, 2);
        for (i, r) in out.iter().enumerate().skip(1) {
            assert!(inside(*r, out[0]), "node {i}: {out:?}");
        }
    }

    pub(crate) fn random_trees_tile_exactly<S: Subject>() {
        // A fixed-seed LCG: deterministic, no dependency.
        let mut seed = 0x2545_f491_4f6c_dd1du64;
        let mut next = |n: u64| {
            seed = seed
                .wrapping_mul(6364136223846793005)
                .wrapping_add(1442695040888963407);
            (seed >> 33) % n
        };
        for _ in 0..500 {
            let mut nodes = vec![split(
                None,
                if next(2) == 0 {
                    Direction::Row
                } else {
                    Direction::Column
                },
                next(3) as u16,
                RATIO,
            )];
            let mut splits = vec![0usize];
            for _ in 0..next(12) {
                let parent = splits[next(splits.len() as u64) as usize];
                let item = grow((1 + next(9)) as f32 / 10.0);
                if next(3) == 0 {
                    let dir = if next(2) == 0 {
                        Direction::Row
                    } else {
                        Direction::Column
                    };
                    nodes.push(split(Some(parent), dir, next(3) as u16, item));
                    splits.push(nodes.len() - 1);
                } else {
                    nodes.push(leaf(parent, item));
                }
            }
            // Preorder: a stable sort by depth-first order of the parent links.
            let nodes = preorder(&nodes);
            let (w, h) = (200 + next(300) as u16, 100 + next(200) as u16);
            let out = run::<S>(&nodes, w, h);
            for (p, node) in nodes.iter().enumerate() {
                let NodeKind::Split { direction, gap } = node.kind else {
                    continue;
                };
                let kids: Vec<usize> = (0..nodes.len())
                    .filter(|&i| nodes[i].parent == Some(p))
                    .collect();
                let pr = out[p];
                let (mut at, end) = match direction {
                    Direction::Row => (pr.left, pr.left + pr.width),
                    Direction::Column => (pr.top, pr.top + pr.height),
                };
                for (j, &k) in kids.iter().enumerate() {
                    let r = out[k];
                    let (start, len, cross) = match direction {
                        Direction::Row => {
                            (r.left, r.width, (r.top, r.height) == (pr.top, pr.height))
                        }
                        Direction::Column => {
                            (r.top, r.height, (r.left, r.width) == (pr.left, pr.width))
                        }
                    };
                    assert!(cross, "child {k} spans its parent's cross axis: {out:?}");
                    assert_eq!(
                        start, at,
                        "child {k} follows its sibling: {nodes:?} {out:?}"
                    );
                    at = start + len + if j + 1 < kids.len() { gap } else { 0 };
                }
                if !kids.is_empty() {
                    assert_eq!(at, end, "children of {p} fill it: {nodes:?} {out:?}");
                }
            }
        }
    }

    fn preorder(nodes: &[FlexNode]) -> Vec<FlexNode> {
        fn visit(nodes: &[FlexNode], i: usize, parent: Option<usize>, out: &mut Vec<FlexNode>) {
            let at = out.len();
            out.push(FlexNode { parent, ..nodes[i] });
            for c in (0..nodes.len()).filter(|&c| nodes[c].parent == Some(i)) {
                visit(nodes, c, Some(at), out);
            }
        }
        let mut out = Vec::with_capacity(nodes.len());
        visit(nodes, 0, None, &mut out);
        out
    }

    pub(crate) fn invalid_trees_are_rejected<S: Subject>() {
        let s = S::new();
        let root = split(None, Direction::Row, 0, RATIO);
        assert_eq!(s.layout(&[], 10, 10), Err(FlexError::Empty));
        assert_eq!(
            s.layout(&[leaf(0, RATIO)], 10, 10),
            Err(FlexError::BadParent(0))
        );
        assert_eq!(
            s.layout(&[root, leaf(1, RATIO)], 10, 10),
            Err(FlexError::BadParent(1))
        );
        assert_eq!(
            s.layout(
                &[
                    root,
                    FlexNode {
                        parent: None,
                        ..leaf(0, RATIO)
                    }
                ],
                10,
                10
            ),
            Err(FlexError::BadParent(1))
        );
        let lone = FlexNode {
            parent: None,
            kind: NodeKind::Leaf,
            item: RATIO,
        };
        assert_eq!(
            s.layout(&[lone, leaf(0, RATIO)], 10, 10),
            Err(FlexError::BadParent(1))
        );
        for bad in [f32::NAN, f32::INFINITY, -1.0] {
            assert_eq!(
                s.layout(&[root, leaf(0, grow(bad))], 10, 10),
                Err(FlexError::BadValue(1))
            );
            let shrink = FlexItem {
                shrink: bad,
                ..RATIO
            };
            assert_eq!(
                s.layout(&[root, leaf(0, shrink)], 10, 10),
                Err(FlexError::BadValue(1))
            );
        }
    }
}
