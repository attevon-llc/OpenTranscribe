//! A list of loaded models that a running engine can add to, and withdraw from, while jobs read it.
//!
//! A model set installed from the admin surface (`models::install`) is registered with the
//! recogniser without a restart: it is appended here. A set removed from the admin surface is
//! withdrawn: its entry stays where it is but no lookup finds it again. Nothing is ever reordered,
//! so an index a route settled before a change still names the same model (or, once withdrawn, no
//! model) when the job runs. Readers take an `Arc` of the entry and hold no lock across an await.

use std::sync::{Arc, PoisonError, RwLock};

struct Slot<T> {
    item: Arc<T>,
    withdrawn: bool,
}

/// The list.
pub(crate) struct HotList<T>(RwLock<Vec<Slot<T>>>);

impl<T> std::fmt::Debug for HotList<T> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("HotList").field("len", &self.len()).finish()
    }
}

impl<T> Default for HotList<T> {
    fn default() -> Self {
        Self(RwLock::new(Vec::new()))
    }
}

impl<T> HotList<T> {
    /// A list holding `items`, in order.
    #[must_use]
    pub(crate) fn new(items: Vec<T>) -> Self {
        Self(RwLock::new(
            items
                .into_iter()
                .map(|item| Slot {
                    item: Arc::new(item),
                    withdrawn: false,
                })
                .collect(),
        ))
    }

    fn read(&self) -> std::sync::RwLockReadGuard<'_, Vec<Slot<T>>> {
        self.0.read().unwrap_or_else(PoisonError::into_inner)
    }

    #[cfg(any(
        test,
        feature = "whisper-cpu",
        feature = "native-whisper",
        feature = "parakeet"
    ))]
    fn write(&self) -> std::sync::RwLockWriteGuard<'_, Vec<Slot<T>>> {
        self.0.write().unwrap_or_else(PoisonError::into_inner)
    }

    /// Every entry ever added, withdrawn ones included, in order: index `i` of the snapshot is
    /// index `i` of [`Self::get`].
    #[must_use]
    pub(crate) fn snapshot(&self) -> Vec<Arc<T>> {
        self.read().iter().map(|s| Arc::clone(&s.item)).collect()
    }

    /// The entries not withdrawn, in order.
    #[must_use]
    pub(crate) fn live(&self) -> Vec<Arc<T>> {
        self.read()
            .iter()
            .filter(|s| !s.withdrawn)
            .map(|s| Arc::clone(&s.item))
            .collect()
    }

    /// The entry at `index`; `None` past the end or once withdrawn.
    #[must_use]
    pub(crate) fn get(&self, index: usize) -> Option<Arc<T>> {
        self.read()
            .get(index)
            .filter(|s| !s.withdrawn)
            .map(|s| Arc::clone(&s.item))
    }

    /// The first entry (a family's default), unless withdrawn.
    #[must_use]
    pub(crate) fn first(&self) -> Option<Arc<T>> {
        self.get(0)
    }

    /// The index of the first entry not withdrawn that `matches` accepts.
    pub(crate) fn position(&self, matches: impl Fn(&T) -> bool) -> Option<usize> {
        self.read()
            .iter()
            .position(|s| !s.withdrawn && matches(&s.item))
    }

    /// Whether `matches` accepts a withdrawn entry and no live one.
    pub(crate) fn is_withdrawn(&self, matches: impl Fn(&T) -> bool) -> bool {
        let slots = self.read();
        slots.iter().any(|s| s.withdrawn && matches(&s.item))
            && !slots.iter().any(|s| !s.withdrawn && matches(&s.item))
    }

    /// How many entries were ever added.
    #[must_use]
    pub(crate) fn len(&self) -> usize {
        self.read().len()
    }

    /// Whether nothing was ever added.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// Appends `item` unless a live entry `same` accepts is already there; true when it was added.
    #[cfg(any(
        test,
        feature = "whisper-cpu",
        feature = "native-whisper",
        feature = "parakeet"
    ))]
    pub(crate) fn push_unless(&self, item: T, same: impl Fn(&T) -> bool) -> bool {
        let mut slots = self.write();
        if slots.iter().any(|s| !s.withdrawn && same(&s.item)) {
            return false;
        }
        slots.push(Slot {
            item: Arc::new(item),
            withdrawn: false,
        });
        true
    }

    /// Withdraws the live entry at `index`; false when there is none.
    #[cfg(any(
        test,
        feature = "whisper-cpu",
        feature = "native-whisper",
        feature = "parakeet"
    ))]
    pub(crate) fn withdraw(&self, index: usize) -> bool {
        self.set_withdrawn(index, true)
    }

    /// Puts back the entry at `index` withdrawn by [`Self::withdraw`]; false when there is none.
    #[cfg(any(
        test,
        feature = "whisper-cpu",
        feature = "native-whisper",
        feature = "parakeet"
    ))]
    pub(crate) fn restore(&self, index: usize) -> bool {
        self.set_withdrawn(index, false)
    }

    #[cfg(any(
        test,
        feature = "whisper-cpu",
        feature = "native-whisper",
        feature = "parakeet"
    ))]
    fn set_withdrawn(&self, index: usize, withdrawn: bool) -> bool {
        let mut slots = self.write();
        match slots.get_mut(index) {
            Some(s) if s.withdrawn != withdrawn => {
                s.withdrawn = withdrawn;
                true
            }
            _ => false,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_index_handed_out_before_an_addition_names_the_same_entry_after_it() {
        let list = HotList::new(vec!["a", "b"]);
        let b = list.position(|e| *e == "b").unwrap_or(usize::MAX);
        assert!(list.push_unless("c", |e| *e == "c"));
        assert_eq!(list.get(b).as_deref(), Some(&"b"));
        assert_eq!(list.len(), 3);
        assert_eq!(list.first().as_deref(), Some(&"a"));
    }

    #[test]
    fn an_entry_already_there_is_not_added_twice() {
        let list = HotList::new(vec!["a"]);
        assert!(!list.push_unless("a", |e| *e == "a"));
        assert_eq!(list.len(), 1);
        assert!(HotList::<u8>::default().is_empty());
    }

    #[test]
    fn a_withdrawn_entry_is_found_by_no_lookup_and_keeps_the_others_indexes() {
        let list = HotList::new(vec!["a", "b", "c"]);
        assert!(list.withdraw(1));
        assert!(!list.withdraw(1));
        assert_eq!(list.get(1), None);
        assert_eq!(list.position(|e| *e == "b"), None);
        assert!(list.is_withdrawn(|e| *e == "b"));
        assert_eq!(list.get(2).as_deref(), Some(&"c"));
        assert_eq!(list.snapshot().len(), 3);
        assert_eq!(list.live().len(), 2);
        assert!(list.restore(1));
        assert_eq!(list.position(|e| *e == "b"), Some(1));
    }

    #[test]
    fn a_withdrawn_entry_installed_again_is_appended_as_a_new_entry() {
        let list = HotList::new(vec!["a", "b"]);
        assert!(list.withdraw(1));
        assert!(list.push_unless("b", |e| *e == "b"));
        assert_eq!(list.position(|e| *e == "b"), Some(2));
        assert!(!list.is_withdrawn(|e| *e == "b"));
    }
}
