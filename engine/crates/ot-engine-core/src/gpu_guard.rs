//! The cards a GPU test or development tool must never open on the host it runs on, read from
//! `OT_FORBIDDEN_GPUS`: comma-separated `nvidia-smi` indices, the variable the repository's
//! scripts already read (`scripts/bench/bench_parallel/gpu_policy.py`). Unset or empty names none, so a
//! developer with one card runs the GPU tests as they are; a host that keeps a card for other work
//! sets it, and the scripts that run these tests on such a host pass it explicitly.
//!
//! The rule is a host's, never the product's: the engine itself refuses only the cards its
//! configuration names (`gpu.forbidden`).

/// The variable naming the forbidden cards.
pub const FORBIDDEN_GPUS_VAR: &str = "OT_FORBIDDEN_GPUS";

/// The host indices `value` (the variable's text, `None` when unset) names.
///
/// # Errors
///
/// A message naming the variable and the entry that is not an index.
pub fn forbidden_host_cards(value: Option<&str>) -> Result<Vec<u32>, String> {
    value
        .unwrap_or_default()
        .split(',')
        .map(str::trim)
        .filter(|card| !card.is_empty())
        .map(|card| {
            card.parse::<u32>()
                .map_err(|_| format!("{FORBIDDEN_GPUS_VAR}: `{card}` is not an nvidia-smi index"))
        })
        .collect()
}

/// Whether a process with this `CUDA_VISIBLE_DEVICES` (`visible`) and `CUDA_DEVICE_ORDER`
/// (`order`) may open its cards: always when nothing is `forbidden`; otherwise only when the
/// visible list is set, names host indices in PCI order (the numbering `nvidia-smi` and the
/// forbidden list use; CUDA's default order is `FASTEST_FIRST`), and names none of them.
///
/// # Errors
///
/// A message that says what to set.
pub fn check_visible(
    visible: Option<&str>,
    order: Option<&str>,
    forbidden: &[u32],
) -> Result<(), String> {
    if forbidden.is_empty() {
        return Ok(());
    }
    let refused = |why: &str| {
        Err(format!(
            "refused: {why}; {FORBIDDEN_GPUS_VAR}={forbidden:?} names cards this host keeps for \
             other work (got CUDA_VISIBLE_DEVICES={visible:?}, CUDA_DEVICE_ORDER={order:?})"
        ))
    };
    let visible_text = visible.unwrap_or_default();
    if visible_text.trim().is_empty() {
        return refused("set CUDA_VISIBLE_DEVICES to the allowed cards");
    }
    if order != Some("PCI_BUS_ID") {
        return refused("set CUDA_DEVICE_ORDER=PCI_BUS_ID so the indices are nvidia-smi's");
    }
    for card in visible_text.split(',').map(str::trim) {
        match card.parse::<u32>() {
            Ok(index) if forbidden.contains(&index) => {
                return refused("CUDA_VISIBLE_DEVICES names a forbidden card");
            }
            Ok(_) => {}
            Err(_) => return refused("CUDA_VISIBLE_DEVICES must name host indices"),
        }
    }
    Ok(())
}

/// [`check_visible`] on this process's environment.
///
/// # Errors
///
/// As [`forbidden_host_cards`] and [`check_visible`].
pub fn check_visible_from_env() -> Result<(), String> {
    let var = |name: &str| std::env::var(name).ok();
    let forbidden = forbidden_host_cards(var(FORBIDDEN_GPUS_VAR).as_deref())?;
    check_visible(
        var("CUDA_VISIBLE_DEVICES").as_deref(),
        var("CUDA_DEVICE_ORDER").as_deref(),
        &forbidden,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    const PCI: Option<&str> = Some("PCI_BUS_ID");

    #[test]
    fn unset_or_empty_forbids_nothing_and_a_list_is_parsed() {
        assert_eq!(forbidden_host_cards(None), Ok(vec![]));
        assert_eq!(forbidden_host_cards(Some("")), Ok(vec![]));
        assert_eq!(forbidden_host_cards(Some(" 0, 2 ")), Ok(vec![0, 2]));
        assert!(forbidden_host_cards(Some("0,gpu")).is_err());
    }

    #[test]
    fn with_nothing_forbidden_any_card_runs_card_zero_included() {
        for visible in [None, Some(""), Some("0"), Some("1,0")] {
            assert_eq!(check_visible(visible, None, &[]), Ok(()), "{visible:?}");
        }
    }

    #[test]
    fn a_forbidden_card_is_refused_and_the_others_run() {
        assert!(check_visible(Some("0"), PCI, &[0]).is_err());
        assert!(check_visible(Some("1,0"), PCI, &[0]).is_err());
        assert!(check_visible(Some("2"), PCI, &[1, 2]).is_err());
        assert_eq!(check_visible(Some("1"), PCI, &[0]), Ok(()));
        assert_eq!(check_visible(Some("0"), PCI, &[1, 2]), Ok(()));
    }

    #[test]
    fn with_a_forbidden_card_the_selection_must_be_explicit_and_in_pci_order() {
        assert!(check_visible(None, PCI, &[0]).is_err());
        assert!(check_visible(Some(" "), PCI, &[0]).is_err());
        assert!(check_visible(Some("1"), None, &[0]).is_err());
        assert!(check_visible(Some("1"), Some("FASTEST_FIRST"), &[0]).is_err());
        assert!(check_visible(Some("GPU-abc"), PCI, &[0]).is_err());
    }
}
