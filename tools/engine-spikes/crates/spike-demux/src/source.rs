//! A local file as a [`RangeSource`], so the relay and the child can be exercised without MinIO.

use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;

use crate::range::{RangeSource, SourceError};

/// Ranged reads of a file.
pub struct FileRange {
    file: File,
    size: u64,
}

impl FileRange {
    /// Opens `path`.
    ///
    /// # Errors
    /// Open or stat failure.
    pub fn open(path: &Path) -> Result<Self, SourceError> {
        let file = File::open(path).map_err(|e| SourceError(format!("{}: {e}", path.display())))?;
        let size = file
            .metadata()
            .map_err(|e| SourceError(e.to_string()))?
            .len();
        Ok(Self { file, size })
    }
}

impl RangeSource for FileRange {
    fn size(&mut self) -> Result<u64, SourceError> {
        Ok(self.size)
    }

    fn get(&mut self, offset: u64, len: usize) -> Result<Vec<u8>, SourceError> {
        self.file
            .seek(SeekFrom::Start(offset))
            .map_err(|e| SourceError(e.to_string()))?;
        let mut out = Vec::new();
        self.file
            .by_ref()
            .take(len as u64)
            .read_to_end(&mut out)
            .map_err(|e| SourceError(e.to_string()))?;
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ranges_come_from_the_requested_offsets() {
        let dir = std::env::temp_dir().join(format!("spike-source-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("f.bin");
        std::fs::write(&path, (0..100u8).collect::<Vec<_>>()).unwrap();
        let mut source = FileRange::open(&path).unwrap();
        assert_eq!(source.size().unwrap(), 100);
        assert_eq!(source.get(10, 3).unwrap(), vec![10, 11, 12]);
        assert_eq!(source.get(98, 10).unwrap(), vec![98, 99]);
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
