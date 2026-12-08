//! An append-only list of loaded models that a running engine can add to while jobs read it.
//!
//! A model set installed from the admin surface (`models::install`) is registered with the
//! recogniser without a restart: it is appended here. Nothing is ever removed or reordered, so an
//! index a route settled before an addition still names the same model when the job runs. Readers
//! take an `Arc` of the entry and hold no lock across an await.

use std::sync::{Arc, PoisonError, RwLock};

/// The list.
pub struct HotList<T>(RwLock<Vec<Arc<T>>>);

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
    pub fn new(items: Vec<T>) -> Self {
        Self(RwLock::new(items.into_iter().map(Arc::new).collect()))
    }

    fn read(&self) -> std::sync::RwLockReadGuard<'_, Vec<Arc<T>>> {
        self.0.read().unwrap_or_else(PoisonError::into_inner)
    }

    /// Every entry, in order.
    #[must_use]
    pub fn snapshot(&self) -> Vec<Arc<T>> {
        self.read().clone()
    }

    /// The entry at `index`.
    #[must_use]
    pub fn get(&self, index: usize) -> Option<Arc<T>> {
        self.read().get(index).cloned()
    }

    /// The first entry (a family's default).
    #[must_use]
    pub fn first(&self) -> Option<Arc<T>> {
        self.get(0)
    }

    /// The index of the first entry `matches` accepts.
    pub fn position(&self, matches: impl Fn(&T) -> bool) -> Option<usize> {
        self.read().iter().position(|e| matches(e))
    }

    /// How many entries there are.
    #[must_use]
    pub fn len(&self) -> usize {
        self.read().len()
    }

    /// Whether the list is empty.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// Appends `item` unless an entry `same` accepts is already there; true when it was added.
    pub fn push_unless(&self, item: T, same: impl Fn(&T) -> bool) -> bool {
        let mut items = self.0.write().unwrap_or_else(PoisonError::into_inner);
        if items.iter().any(|e| same(e)) {
            return false;
        }
        items.push(Arc::new(item));
        true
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
}
