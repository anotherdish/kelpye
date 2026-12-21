//! `FlexLayout` on taffy's flexbox.
//!
//! Each call builds a `TaffyTree`, lays it out and drops it: nothing is
//! kept between calls. What this relies on from taffy, each held by a
//! contract test (`interfaces::flex::contract`):
//! - With rounding on, every node's edges are its unrounded absolute edges
//!   rounded, so siblings and gaps tile their parent in whole Cells
//!   (`random_trees_tile_exactly`).
//! - `min_size: 0` on both axes turns off CSS `min-size: auto`, so a split
//!   shrinks below its children's bases and gaps
//!   (`a_nested_split_shrinks_below_its_gaps_and_bars`).
//! - `gap` is put only between the children it is given. Hidden Views are
//!   left out of the tree by the caller, so no gap is kept for them.
//! - CSS hands out only that fraction of the free space when a line's grows
//!   sum below 1 (and likewise for shrinks), so `run` scales such grows and
//!   shrinks to sum to 1: they stay ratios, and the children fill the split.
//!
//! Overflow (fixed children that cannot fit) is cut off here, by clipping
//! each rect to its parent's.

use std::panic::{AssertUnwindSafe, catch_unwind};

use taffy::prelude::*;

use crate::interfaces::flex::{CellRect, Direction, FlexError, FlexLayout, FlexNode, NodeKind};

#[derive(Clone, Copy, Debug, Default)]
pub struct TaffyFlex;

impl FlexLayout for TaffyFlex {
    fn layout(
        &self,
        nodes: &[FlexNode],
        width: u16,
        height: u16,
    ) -> Result<Vec<CellRect>, FlexError> {
        let _span = tracing::info_span!("native.flex.layout", nodes = nodes.len() as u64).entered();
        validate(nodes)?;
        catch_unwind(AssertUnwindSafe(|| run(nodes, width, height)))
            .unwrap_or(Err(FlexError::Internal))
    }
}

fn validate(nodes: &[FlexNode]) -> Result<(), FlexError> {
    if nodes.is_empty() {
        return Err(FlexError::Empty);
    }
    for (i, node) in nodes.iter().enumerate() {
        let parent_ok = match node.parent {
            None => i == 0,
            Some(p) => i > 0 && p < i && matches!(nodes[p].kind, NodeKind::Split { .. }),
        };
        if !parent_ok {
            return Err(FlexError::BadParent(i));
        }
        let ok = |v: f32| v.is_finite() && v >= 0.0;
        if !ok(node.item.grow) || !ok(node.item.shrink) {
            return Err(FlexError::BadValue(i));
        }
    }
    Ok(())
}

/// Each node's (grow, shrink), scaled per split so that those summing in
/// (0, 1) sum to 1.
fn factors(nodes: &[FlexNode]) -> Vec<(f32, f32)> {
    let mut sums = vec![(0.0f32, 0.0f32); nodes.len()];
    for node in nodes {
        if let Some(p) = node.parent {
            sums[p].0 += node.item.grow;
            sums[p].1 += node.item.shrink;
        }
    }
    let scale = |v: f32, sum: f32| if sum > 0.0 && sum < 1.0 { v / sum } else { v };
    nodes
        .iter()
        .map(|n| match n.parent {
            None => (n.item.grow, n.item.shrink),
            Some(p) => (
                scale(n.item.grow, sums[p].0),
                scale(n.item.shrink, sums[p].1),
            ),
        })
        .collect()
}

fn style(node: &FlexNode, (grow, shrink): (f32, f32)) -> Style {
    let (direction, gap) = match node.kind {
        NodeKind::Leaf => (FlexDirection::Row, 0),
        NodeKind::Split {
            direction: Direction::Row,
            gap,
        } => (FlexDirection::Row, gap),
        NodeKind::Split {
            direction: Direction::Column,
            gap,
        } => (FlexDirection::Column, gap),
    };
    let gap = f32::from(gap);
    Style {
        display: Display::Flex,
        flex_direction: direction,
        flex_wrap: FlexWrap::NoWrap,
        align_items: AlignItems::STRETCH,
        gap: match direction {
            FlexDirection::Row => Size {
                width: length(gap),
                height: zero(),
            },
            _ => Size {
                width: zero(),
                height: length(gap),
            },
        },
        flex_grow: grow,
        flex_shrink: shrink,
        flex_basis: length(f32::from(node.item.basis)),
        min_size: Size {
            width: length(0.0),
            height: length(0.0),
        },
        ..Style::default()
    }
}

fn run(nodes: &[FlexNode], width: u16, height: u16) -> Result<Vec<CellRect>, FlexError> {
    let internal = |_| FlexError::Internal;
    let mut tree: TaffyTree<()> = TaffyTree::with_capacity(nodes.len());
    tree.enable_rounding();
    let mut ids = Vec::with_capacity(nodes.len());
    for (i, (node, f)) in nodes.iter().zip(factors(nodes)).enumerate() {
        let mut s = style(node, f);
        if i == 0 {
            s.size = Size {
                width: length(f32::from(width)),
                height: length(f32::from(height)),
            };
        }
        let id = tree.new_leaf(s).map_err(internal)?;
        if let Some(p) = node.parent {
            tree.add_child(ids[p], id).map_err(internal)?;
        }
        ids.push(id);
    }
    let space = Size {
        width: AvailableSpace::Definite(f32::from(width)),
        height: AvailableSpace::Definite(f32::from(height)),
    };
    tree.compute_layout(ids[0], space).map_err(internal)?;

    // Absolute edges as (top, left, bottom, right), each clipped to its parent's.
    let mut edges: Vec<(f32, f32, f32, f32)> = Vec::with_capacity(nodes.len());
    for (i, node) in nodes.iter().enumerate() {
        let l = tree.layout(ids[i]).map_err(internal)?;
        let e = match node.parent {
            None => (0.0, 0.0, f32::from(height), f32::from(width)),
            Some(p) => {
                let (pt, pl, pb, pr) = edges[p];
                let (t, le) = (pt + l.location.y, pl + l.location.x);
                let clip = |v: f32, lo: f32, hi: f32| v.clamp(lo, hi);
                (
                    clip(t, pt, pb),
                    clip(le, pl, pr),
                    clip(t + l.size.height, pt, pb),
                    clip(le + l.size.width, pl, pr),
                )
            }
        };
        edges.push(e);
    }
    // Edges are whole Cells (rounding on) within 0..=u16::MAX, so the casts are exact.
    Ok(edges
        .into_iter()
        .map(|(t, l, b, r)| CellRect {
            top: t.round() as u16,
            left: l.round() as u16,
            width: (r - l).round().max(0.0) as u16,
            height: (b - t).round().max(0.0) as u16,
        })
        .collect())
}

#[cfg(test)]
mod tests {
    use super::TaffyFlex;
    use crate::interfaces::flex::contract::{self, Subject};

    impl Subject for TaffyFlex {
        fn new() -> Self {
            TaffyFlex
        }
    }

    #[test]
    fn the_root_fills_the_size() {
        contract::the_root_fills_the_size::<TaffyFlex>();
    }

    #[test]
    fn equal_grows_split_evenly_with_gaps() {
        contract::equal_grows_split_evenly_with_gaps::<TaffyFlex>();
    }

    #[test]
    fn grows_are_ratios_at_any_size() {
        contract::grows_are_ratios_at_any_size::<TaffyFlex>();
    }

    #[test]
    fn a_fixed_child_keeps_its_cells_while_space_allows() {
        contract::a_fixed_child_keeps_its_cells_while_space_allows::<TaffyFlex>();
    }

    #[test]
    fn rects_are_absolute() {
        contract::rects_are_absolute::<TaffyFlex>();
    }

    #[test]
    fn a_nested_split_shrinks_below_its_gaps_and_bars() {
        contract::a_nested_split_shrinks_below_its_gaps_and_bars::<TaffyFlex>();
    }

    #[test]
    fn overflow_is_clipped_to_the_parent() {
        contract::overflow_is_clipped_to_the_parent::<TaffyFlex>();
    }

    #[test]
    fn random_trees_tile_exactly() {
        contract::random_trees_tile_exactly::<TaffyFlex>();
    }

    #[test]
    fn invalid_trees_are_rejected() {
        contract::invalid_trees_are_rejected::<TaffyFlex>();
    }
}
