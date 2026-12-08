//! The tokenizer an export builds for a fine-tune that ships no `tokenizer.json` (CrisperWhisper:
//! `vocab.json`, `merges.txt` and `tokenizer_config.json` only), on the synthetic Whisper's
//! tokenizer rewritten in CrisperWhisper's layout (`tests/fixtures/synth/crisper/make_layout.py`:
//! every space its own token, holes where the space-prefixed tokens were, a filler declared in a
//! hole and one at the id of a BPE token that stays in the vocabulary). The real files are checked
//! when `OT_WHISPER_TEST_CRISPER_TOKENIZER` names a directory holding them (ids from
//! `transformers` 5.10.4's conversion of the same files, for text without added tokens).

use std::path::{Path, PathBuf};

use ot_whisper::export::tokenizer::snapshot_tokenizer;

type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

fn fixtures() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/synth")
}

fn load(dir: &Path) -> TestResult<tokenizers::Tokenizer> {
    let built = snapshot_tokenizer(dir)?;
    tokenizers::Tokenizer::from_bytes(&built.json).map_err(|e| e.to_string().into())
}

fn ids(tokenizer: &tokenizers::Tokenizer, text: &str) -> TestResult<Vec<u32>> {
    Ok(tokenizer
        .encode(text, false)
        .map_err(|e| e.to_string())?
        .get_ids()
        .to_vec())
}

fn decode(tokenizer: &tokenizers::Tokenizer, ids: &[u32]) -> TestResult<String> {
    tokenizer
        .decode(ids, false)
        .map_err(|e| e.to_string().into())
}

#[test]
fn text_round_trips_with_every_space_its_own_token() -> TestResult {
    let tokenizer = load(&fixtures().join("crisper"))?;
    let space = tokenizer.token_to_id("Ġ").ok_or("no space token")?;
    for text in [
        " so it is, and so forth",
        "Hello world",
        "it is (not) the end? no",
    ] {
        let encoded = ids(&tokenizer, text)?;
        assert_eq!(decode(&tokenizer, &encoded)?, text);
        let spaces = text.matches(' ').count();
        assert_eq!(
            encoded.iter().filter(|&&id| id == space).count(),
            spaces,
            "{text:?} -> {encoded:?}"
        );
    }
    Ok(())
}

#[test]
fn added_tokens_keep_their_declared_ids_across_the_holes() -> TestResult {
    let dir = fixtures().join("crisper");
    let built = snapshot_tokenizer(&dir)?;
    let tokenizer = load(&dir)?;
    // A filler declared in a hole of the vocabulary, and the specials after the vocabulary,
    // keep their ids although the vocabulary has fewer entries than its highest id.
    assert_eq!(built.added.get("[UM]"), Some(&256));
    assert_eq!(ids(&tokenizer, " [UM]")?, [220, 256]);
    assert_eq!(tokenizer.token_to_id("<|endoftext|>"), Some(535));
    assert_eq!(tokenizer.token_to_id("<|startoftranscript|>"), Some(536));
    // A filler declared at the id of a BPE token: the BPE string still encodes to the id, the id
    // decodes to the filler, as the slow tokenizer's added_tokens_decoder wins over its encoder.
    assert_eq!(ids(&tokenizer, "on")?, [263]);
    assert_eq!(decode(&tokenizer, &[263])?, "[v_sp_1]");
    for (content, id) in &built.added {
        assert_eq!(tokenizer.token_to_id(content), Some(*id), "{content}");
    }
    Ok(())
}

#[test]
fn the_built_file_is_the_same_bytes_every_time() -> TestResult {
    let dir = fixtures().join("crisper");
    assert_eq!(
        snapshot_tokenizer(&dir)?.json,
        snapshot_tokenizer(&dir)?.json
    );
    Ok(())
}

#[test]
fn a_snapshot_tokenizer_json_is_copied_as_published() -> TestResult {
    let model = fixtures().join("model");
    assert_eq!(
        snapshot_tokenizer(&model)?.json,
        std::fs::read(model.join("tokenizer.json"))?
    );
    Ok(())
}

#[test]
fn a_snapshot_without_any_tokenizer_is_refused_naming_the_file() -> TestResult {
    let dir = tempfile::tempdir()?;
    let err = snapshot_tokenizer(dir.path())
        .err()
        .ok_or("a snapshot without a tokenizer exported")?;
    assert!(err.to_string().contains("tokenizer_config.json"), "{err}");
    Ok(())
}

/// nyralabs/CrisperWhisper @ 5a513ffabb3429bb61da3521c4e24fbd33ec3e7c.
#[test]
fn crisperwhispers_own_files_tokenize_as_transformers_does() -> TestResult {
    let Some(dir) = std::env::var_os("OT_WHISPER_TEST_CRISPER_TOKENIZER") else {
        eprintln!("skipped: OT_WHISPER_TEST_CRISPER_TOKENIZER is not set");
        return Ok(());
    };
    let tokenizer = load(Path::new(&dir))?;
    let cases: [(&str, &[u32]); 2] = [
        ("Hello world", &[2425, 220, 1002]),
        (
            "Grüezi mitenand, ¿qué tal? 東京",
            &[
                38908, 68, 3992, 220, 43265, 293, 11, 220, 3841, 8057, 220, 4023, 30, 220, 18413,
                31375,
            ],
        ),
    ];
    for (text, want) in cases {
        assert_eq!(ids(&tokenizer, text)?, want, "{text}");
        assert_eq!(decode(&tokenizer, want)?, text);
    }
    // tokenizer_config.json's ids. transformers 5.10.4 numbers [UM] 45070 (after the 45,066
    // vocabulary entries, colliding with "Deutschen"); the model was trained with 4.37.2's slow
    // tokenizer, which keeps the declared ids.
    assert_eq!(ids(&tokenizer, " [UM]")?, [220, 35481]);
    assert_eq!(decode(&tokenizer, &[21113])?, "[v_sp_1]");
    for (token, id) in [
        ("<|endoftext|>", 50257),
        ("<|startoftranscript|>", 50258),
        ("<|en|>", 50259),
        ("<|translate|>", 50359),
        ("<|transcribe|>", 50360),
        ("<|startofprev|>", 50362),
        ("<|notimestamps|>", 50364),
        ("<|30.00|>", 51865),
    ] {
        assert_eq!(tokenizer.token_to_id(token), Some(id), "{token}");
    }
    Ok(())
}
