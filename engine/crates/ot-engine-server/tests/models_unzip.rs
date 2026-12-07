//! `ot-engine models convert` of a `zip-member` file: NLTK publishes its Punkt models only as
//! `punkt_tab.zip`, so the set pins the zip and each file the engine reads from it, and the
//! conversion writes those members out byte for byte. No network, no GPU.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::io::Write;
use std::path::Path;

use ot_engine_server::models::convert;
use ot_engine_server::models::manifest::{EMBEDDED, Manifest};
use ot_engine_server::models::provision::{self, State};
use sha2::{Digest, Sha256};

const REVISION: &str = "release-1";
const ENGLISH: &[u8] = b"collocations of the english model\n";

fn sha(bytes: &[u8]) -> String {
    ot_engine_server::models::hex(&Sha256::digest(bytes))
}

/// A zip with `punkt_tab/english/collocations.tab` (and a member nothing pins).
fn zip_bytes() -> Vec<u8> {
    let mut out = std::io::Cursor::new(Vec::new());
    let mut zip = zip::ZipWriter::new(&mut out);
    let opts = zip::write::SimpleFileOptions::default()
        .compression_method(zip::CompressionMethod::Deflated);
    zip.add_directory("punkt_tab/english/", opts).unwrap();
    zip.start_file("punkt_tab/english/collocations.tab", opts)
        .unwrap();
    zip.write_all(ENGLISH).unwrap();
    zip.start_file("punkt_tab/README", opts).unwrap();
    zip.write_all(b"not pinned").unwrap();
    zip.finish().unwrap();
    out.into_inner()
}

fn manifest(zip: &[u8], member: &str, output: &[u8]) -> Manifest {
    Manifest::parse(&format!(
        "schema = 1\n[sets.punkt]\nsource = \"url\"\nrepository = \"nltk/nltk_data\"\n\
         revision = \"{REVISION}\"\ndir = \"punkt\"\nlicense = \"Apache-2.0\"\ngated = false\n\
         [[sets.punkt.files]]\nname = \"punkt_tab.zip\"\nurl = \"https://example.com/p.zip\"\n\
         size = {}\nsha256 = \"{}\"\n\
         [[sets.punkt.converted]]\nname = \"{member}\"\nfrom = [\"punkt_tab.zip\"]\n\
         kind = \"zip-member\"\nsize = {}\nsha256 = \"{}\"\n",
        zip.len(),
        sha(zip),
        output.len(),
        sha(output)
    ))
    .unwrap()
}

fn place(root: &Path, zip: &[u8]) -> std::path::PathBuf {
    let dir = root.join("punkt").join(REVISION);
    std::fs::create_dir_all(&dir).unwrap();
    std::fs::write(dir.join("punkt_tab.zip"), zip).unwrap();
    dir
}

#[test]
fn a_zip_member_is_written_out_at_its_path_and_verifies() {
    let zip = zip_bytes();
    let root = tempfile::tempdir().unwrap();
    let dir = place(root.path(), &zip);
    let member = "punkt_tab/english/collocations.tab";
    let manifest = manifest(&zip, member, ENGLISH);
    let done = convert::convert_set(root.path(), &manifest, "punkt").unwrap();
    assert_eq!(done.len(), 1);
    assert!(!done[0].already);
    assert_eq!(std::fs::read(dir.join(member)).unwrap(), ENGLISH);
    assert!(
        !dir.join("punkt_tab/README").exists(),
        "only pinned members"
    );
    provision::verify(root.path(), &manifest, "punkt").unwrap();
    assert_eq!(
        provision::evaluate(root.path(), &manifest, "punkt").state,
        State::Verified
    );
    let again = convert::convert_set(root.path(), &manifest, "punkt").unwrap();
    assert!(again[0].already);
}

#[test]
fn a_member_that_is_not_its_pin_is_never_moved_into_place() {
    let zip = zip_bytes();
    let root = tempfile::tempdir().unwrap();
    let dir = place(root.path(), &zip);
    let member = "punkt_tab/english/collocations.tab";
    let manifest = manifest(&zip, member, b"other bytes");
    let err = convert::convert_set(root.path(), &manifest, "punkt")
        .unwrap_err()
        .to_string();
    assert!(err.contains("the manifest pins"), "{err}");
    assert!(!dir.join(member).exists());
    assert!(!dir.join(format!("{member}.partial")).exists());
}

#[test]
fn a_member_the_zip_does_not_have_is_an_error() {
    let zip = zip_bytes();
    let root = tempfile::tempdir().unwrap();
    place(root.path(), &zip);
    let manifest = manifest(&zip, "punkt_tab/klingon/collocations.tab", ENGLISH);
    let err = convert::convert_set(root.path(), &manifest, "punkt")
        .unwrap_err()
        .to_string();
    assert!(err.contains("punkt_tab/klingon/collocations.tab"), "{err}");
}

/// The shipped Punkt set: NLTK's punkt_tab.zip, and every file of every language the engine's
/// splitter reads, each pinned.
#[test]
fn the_shipped_punkt_set_pins_every_language_file_of_the_zip() {
    let manifest = Manifest::parse(EMBEDDED).unwrap();
    let set = manifest.set("punkt-tab").unwrap();
    let [zip] = set.files.as_slice() else {
        panic!("one pulled file")
    };
    assert_eq!(zip.name, "punkt_tab.zip");
    let english: Vec<&str> = set
        .converted
        .iter()
        .map(|c| c.name.as_str())
        .filter(|n| n.starts_with("punkt_tab/english/"))
        .collect();
    assert_eq!(english.len(), 4, "{english:?}");
    assert!(
        set.converted
            .iter()
            .all(|c| c.kind == "zip-member" && c.from == ["punkt_tab.zip"])
    );
}
