//! Reading one member out of a `.nemo` archive: a tar, plain or gzipped, with a bound on what a
//! member may expand to.

use std::io::{Read, Seek, SeekFrom, Write};
use std::path::Path;

use super::failed;
use crate::models::ModelsError;

/// The two bytes every gzip member starts with (RFC 1952, section 2.3.1).
const GZIP_MAGIC: [u8; 2] = [0x1f, 0x8b];
/// The most bytes deflate expands one byte to (zlib's technical details: "the limit is 1032:1").
const DEFLATE_MAX_RATIO: u64 = 1_032;

/// The tar stream of the archive at `path` and the most bytes a member of it can hold: the file's
/// length for a plain tar, deflate's maximum expansion of it for a gzipped one (NeMo writes
/// either: `tarfile.open` reads both, and Nemotron 3.5 ASR Streaming's `.nemo` is gzipped). Every
/// gzip member is read, as Python's `gzip` reads them.
fn open_archive(path: &Path) -> Result<(Box<dyn Read>, u64), ModelsError> {
    let io = |e| ModelsError::io(format!("reading {}", path.display()), e);
    let mut file = std::fs::File::open(path).map_err(io)?;
    let len = file.metadata().map_err(io)?.len();
    let mut magic = [0_u8; 2];
    let gzipped = file.read_exact(&mut magic).is_ok() && magic == GZIP_MAGIC;
    file.seek(SeekFrom::Start(0)).map_err(io)?;
    let file = std::io::BufReader::new(file);
    Ok(if gzipped {
        (
            Box::new(flate2::bufread::MultiGzDecoder::new(file)),
            len.saturating_mul(DEFLATE_MAX_RATIO),
        )
    } else {
        (Box::new(file), len)
    })
}

/// Copies the one member of `archive` whose path ends with `suffix` into `out`, reading no more
/// than the archive can hold ([`open_archive`]).
pub(super) fn copy_member(
    archive: &Path,
    suffix: &str,
    out: &mut impl Write,
) -> Result<(), ModelsError> {
    let (stream, limit) = open_archive(archive)?;
    let mut tar = tar::Archive::new(stream);
    let entries = tar
        .entries()
        .map_err(|e| ModelsError::io(format!("reading {}", archive.display()), e))?;
    let mut found = 0_usize;
    for entry in entries {
        let mut entry =
            entry.map_err(|e| ModelsError::io(format!("reading {}", archive.display()), e))?;
        let matches = entry
            .path()
            .map_err(|e| ModelsError::io(format!("reading {}", archive.display()), e))?
            .to_string_lossy()
            .ends_with(suffix);
        if !matches {
            continue;
        }
        found += 1;
        if found > 1 {
            return Err(failed(format!(
                "{}: more than one member ends with `{suffix}`",
                archive.display()
            )));
        }
        if entry.size() > limit {
            return Err(failed(format!(
                "{}: `{suffix}` is {} bytes, more than the {limit} its archive holds",
                archive.display(),
                entry.size()
            )));
        }
        std::io::copy(&mut (&mut entry).take(limit), out)
            .map_err(|e| ModelsError::io(format!("extracting `{suffix}`"), e))?;
    }
    if found == 0 {
        return Err(failed(format!(
            "{}: no member ends with `{suffix}`",
            archive.display()
        )));
    }
    Ok(())
}
