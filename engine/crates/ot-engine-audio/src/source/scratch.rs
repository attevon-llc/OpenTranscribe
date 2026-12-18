//! A file under the scratch root: the handoff from the Python workers.
//!
//! The path is opened **beneath** a directory handle with `cap-std`, one component at a time and
//! without following symlinks, so neither `..`, an absolute path outside the root nor a symlink
//! can leave the root.

use std::fs::File;
use std::os::unix::fs::FileExt as _;
use std::path::{Component, Path};
use std::sync::Arc;

use bytes::Bytes;
use cap_fs_ext::{DirExt as _, FollowSymlinks, OpenOptionsFollowExt as _};
use cap_std::ambient_authority;
use cap_std::fs::{Dir, OpenOptions};
use rustix::io::Errno;

use super::{ByteCounter, FetchError, MediaSource, clamp_range};

/// Positioned reads of one file under the scratch root.
pub(crate) struct ScratchFileSource {
    file: Arc<File>,
    size: u64,
    read: Arc<ByteCounter>,
}

impl std::fmt::Debug for ScratchFileSource {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ScratchFileSource")
            .field("size", &self.size)
            .finish_non_exhaustive()
    }
}

impl ScratchFileSource {
    /// The open file, for readers that need `Read + Seek` (the WAV handoff).
    pub(crate) fn file(&self) -> &File {
        &self.file
    }

    /// Opens `path` (absolute under `root`, or relative to it).
    ///
    /// # Errors
    /// [`FetchError::PathEscape`] for `..`, a path outside the root or a symlink on the way;
    /// [`FetchError::NotFound`] for a missing file.
    pub(crate) fn open(
        root: &Path,
        path: &Path,
        read: Arc<ByteCounter>,
    ) -> Result<Self, FetchError> {
        let relative = path.strip_prefix(root).unwrap_or(path);
        if relative.is_absolute() {
            return Err(FetchError::PathEscape);
        }
        let mut names = Vec::new();
        for component in relative.components() {
            match component {
                Component::Normal(name) => names.push(name),
                Component::CurDir => {}
                _ => return Err(FetchError::PathEscape),
            }
        }
        let (file_name, parents) = names.split_last().ok_or(FetchError::PathEscape)?;
        let mut dir = Dir::open_ambient_dir(root, ambient_authority()).map_err(io_error)?;
        for name in parents {
            dir = dir.open_dir_nofollow(name).map_err(io_error)?;
        }
        let mut options = OpenOptions::new();
        options.read(true).follow(FollowSymlinks::No);
        let file = dir
            .open_with(file_name, &options)
            .map_err(io_error)?
            .into_std();
        let metadata = file.metadata().map_err(io_error)?;
        if !metadata.is_file() {
            return Err(FetchError::PathEscape);
        }
        Ok(Self {
            size: metadata.len(),
            file: Arc::new(file),
            read,
        })
    }
}

fn io_error(error: std::io::Error) -> FetchError {
    // cap-std reports a path that leaves the sandbox as EPERM, and O_NOFOLLOW on a symlink as
    // ELOOP (ENOTDIR when a parent is not a directory).
    match Errno::from_io_error(&error) {
        Some(Errno::PERM | Errno::LOOP | Errno::NOTDIR) => FetchError::PathEscape,
        _ if error.kind() == std::io::ErrorKind::NotFound => FetchError::NotFound,
        _ => FetchError::Transport(error.to_string()),
    }
}

#[async_trait::async_trait]
impl MediaSource for ScratchFileSource {
    fn len(&self) -> Option<u64> {
        Some(self.size)
    }

    async fn read_at(&self, offset: u64, len: u32) -> Result<Bytes, FetchError> {
        let Some(range) = clamp_range(offset, len, self.size) else {
            return Ok(Bytes::new());
        };
        let file = Arc::clone(&self.file);
        let want = usize::try_from(range.end - range.start)
            .map_err(|e| FetchError::Transport(e.to_string()))?;
        let bytes = tokio::task::spawn_blocking(move || {
            let mut buf = vec![0u8; want];
            file.read_exact_at(&mut buf, range.start).map(|()| buf)
        })
        .await
        .map_err(|e| FetchError::Transport(e.to_string()))?
        .map_err(io_error)?;
        self.read.add(bytes.len());
        Ok(Bytes::from(bytes))
    }
}

#[cfg(test)]
mod tests {
    use std::os::unix::fs::symlink;

    use super::*;

    fn counter() -> Arc<ByteCounter> {
        Arc::default()
    }

    #[tokio::test]
    async fn reads_a_file_under_the_root_by_absolute_or_relative_path() {
        let root = tempfile::tempdir().unwrap();
        std::fs::create_dir(root.path().join("job")).unwrap();
        std::fs::write(root.path().join("job/a.wav"), b"0123456789").unwrap();
        for path in [root.path().join("job/a.wav"), "job/a.wav".into()] {
            let src = ScratchFileSource::open(root.path(), &path, counter()).unwrap();
            assert_eq!(src.len(), Some(10));
            assert_eq!(&src.read_at(3, 4).await.unwrap()[..], b"3456");
            assert_eq!(&src.read_at(8, 99).await.unwrap()[..], b"89");
            assert!(src.read_at(10, 1).await.unwrap().is_empty());
        }
    }

    #[test]
    fn path_outside_scratch_root_is_refused() {
        let root = tempfile::tempdir().unwrap();
        let outside = tempfile::tempdir().unwrap();
        std::fs::write(outside.path().join("secret"), b"x").unwrap();
        for path in [
            outside.path().join("secret"),
            "../secret".into(),
            "job/../../secret".into(),
            "/etc/passwd".into(),
        ] {
            let err = ScratchFileSource::open(root.path(), &path, counter()).err();
            assert!(
                matches!(err, Some(FetchError::PathEscape)),
                "{path:?}: {err:?}"
            );
        }
    }

    #[test]
    fn symlink_escape_is_refused() {
        let root = tempfile::tempdir().unwrap();
        let outside = tempfile::tempdir().unwrap();
        std::fs::write(outside.path().join("secret"), b"x").unwrap();
        symlink(outside.path().join("secret"), root.path().join("file_link")).unwrap();
        symlink(outside.path(), root.path().join("dir_link")).unwrap();
        // a symlink that stays inside the root is refused too: the rule is "no symlinks"
        std::fs::write(root.path().join("real"), b"y").unwrap();
        symlink(root.path().join("real"), root.path().join("inner_link")).unwrap();
        for path in ["file_link", "dir_link/secret", "inner_link"] {
            let err = ScratchFileSource::open(root.path(), Path::new(path), counter()).err();
            assert!(
                matches!(err, Some(FetchError::PathEscape)),
                "{path}: {err:?}"
            );
        }
    }

    #[test]
    fn a_missing_file_and_a_directory_are_distinguished() {
        let root = tempfile::tempdir().unwrap();
        std::fs::create_dir(root.path().join("d")).unwrap();
        assert!(matches!(
            ScratchFileSource::open(root.path(), Path::new("nope"), counter()).err(),
            Some(FetchError::NotFound)
        ));
        assert!(ScratchFileSource::open(root.path(), Path::new("d"), counter()).is_err());
    }
}
