//! The licence step of `ot-engine models pull`: show the licence a set's manifest entry names,
//! take the operator's acceptance, record it (plan D15).
//!
//! Only a typed `accept` on a terminal, or `--accept-licence <id>@<12 hex of the version>`, is
//! consent. Nothing is implied: a script that does not name the exact licence version it accepts
//! is refused, and so is a flag for another version.

use std::io::{BufRead, Write};
use std::path::Path;

use ot_engine_server::models::ModelsError;
use ot_engine_server::models::acceptance::{self, AcceptedBy, Method, Record};
use ot_engine_server::models::manifest::{Manifest, ModelSet};

/// How the operator may consent in this run.
pub(crate) struct Consent<'a> {
    /// `--accept-licence`, if given.
    pub flag: Option<&'a str>,
    /// `method` recorded for a typed acceptance.
    pub typed_method: Method,
    /// Whether stdin and stdout are a terminal, so the text can be read and `accept` typed.
    pub interactive: bool,
}

/// The set a licence step is for.
pub(crate) struct Target<'a> {
    /// Models root, where the acceptance log lives.
    pub root: &'a Path,
    /// The manifest the set is in.
    pub manifest: &'a Manifest,
    /// The set's name.
    pub name: &'a str,
}

/// Makes sure the target set is accepted: a set with no licence, or one already on record, passes
/// untouched; otherwise the licence file is fetched (and hash-checked against the manifest), shown,
/// and consent taken. Nothing else of the set is downloaded.
///
/// `fetch_licence` downloads that one file; the caller owns it because `models_cli` is the only
/// module allowed to open a connection (a test keeps it so).
pub(crate) fn ensure(
    target: &Target<'_>,
    fetch_licence: &mut dyn FnMut() -> Result<(), ModelsError>,
    consent: &Consent<'_>,
    input: &mut dyn BufRead,
    out: &mut dyn Write,
) -> Result<(), ModelsError> {
    let Target {
        root,
        manifest,
        name,
    } = *target;
    let set = manifest.set(name)?;
    if set.acceptance.is_none() || acceptance::is_accepted(root, name, set) {
        return Ok(());
    }
    fetch_licence()?;
    let path = set.licence_path(root).unwrap_or_default();
    let text = std::fs::read_to_string(&path)
        .map_err(|e| ModelsError::io(format!("reading {}", path.display()), e))?;
    let shown = Shown {
        name,
        set,
        text: &text,
    };
    let method = take_consent(&shown, consent, input, out)?;
    let record = Record::now(name, set, AcceptedBy::from_env(), method)
        .ok_or_else(|| ModelsError::Manifest(format!("set `{name}` has no licence")))?;
    acceptance::append(root, &record)?;
    let _ = writeln!(out, "recorded the acceptance of set `{name}`");
    Ok(())
}

/// A licence on its way to the operator.
struct Shown<'a> {
    name: &'a str,
    set: &'a ModelSet,
    text: &'a str,
}

fn take_consent(
    shown: &Shown<'_>,
    consent: &Consent<'_>,
    input: &mut dyn BufRead,
    out: &mut dyn Write,
) -> Result<Method, ModelsError> {
    let Shown {
        name: set_name,
        set,
        text,
    } = *shown;
    let refused = || {
        ModelsError::not_accepted(set_name, set)
            .unwrap_or_else(|| ModelsError::Manifest(format!("set `{set_name}` has no licence")))
    };
    let (Some(a), Some(token)) = (set.acceptance.as_ref(), set.acceptance_token()) else {
        return Err(refused());
    };
    let _ = writeln!(
        out,
        "set `{set_name}` is published under the licence `{}` ({}), version {token}",
        a.licence_id, a.url
    );
    if let Some(given) = consent.flag {
        if given == token {
            return Ok(Method::Flag);
        }
        let _ = writeln!(
            std::io::stderr(),
            "--accept-licence {given} does not name the licence this build pins; it is {token}"
        );
        return Err(refused());
    }
    if !consent.interactive {
        return Err(refused());
    }
    let _ = writeln!(out, "\n{text}\n");
    let _ = write!(
        out,
        "Type `accept` to accept this licence for `{set_name}`: "
    );
    let _ = out.flush();
    let mut answer = String::new();
    input
        .read_line(&mut answer)
        .map_err(|e| ModelsError::io("reading the answer", e))?;
    if answer.trim() == "accept" {
        Ok(consent.typed_method)
    } else {
        Err(refused())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn manifest() -> Manifest {
        Manifest::parse(
            "schema = 1\n[sets.g]\nrepository = \"a/b\"\n\
             revision = \"0123456789abcdef0123456789abcdef01234567\"\ndir = \"g\"\nlicense = \"x\"\n\
             gated = false\n[sets.g.acceptance]\nlicence_id = \"lic\"\nfile = \"LICENSE\"\n\
             url = \"https://e.com\"\n[[sets.g.files]]\nname = \"LICENSE\"\nsize = 1\n\
             sha256 = \"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\"\n",
        )
        .unwrap()
    }

    fn run(flag: Option<&str>, interactive: bool, typed: &str) -> Result<Method, ModelsError> {
        let m = manifest();
        let consent = Consent {
            flag,
            typed_method: Method::DownloadScript,
            interactive,
        };
        let shown = Shown {
            name: "g",
            set: m.set("g").unwrap(),
            text: "LICENCE TEXT",
        };
        take_consent(&shown, &consent, &mut typed.as_bytes(), &mut Vec::new())
    }

    #[test]
    fn only_the_typed_word_on_a_terminal_or_the_exact_flag_is_consent() {
        assert_eq!(run(None, true, "accept\n").unwrap(), Method::DownloadScript);
        assert_eq!(
            run(Some("lic@aaaaaaaaaaaa"), false, "").unwrap(),
            Method::Flag
        );
        for (flag, interactive, typed) in [
            (None, true, "yes\n"),
            (None, true, ""),
            (None, false, "accept\n"),
            (Some("lic@bbbbbbbbbbbb"), true, "accept\n"),
            (Some("other@aaaaaaaaaaaa"), false, ""),
            (Some("lic"), false, ""),
        ] {
            let err = run(flag, interactive, typed).unwrap_err();
            assert!(
                matches!(err, ModelsError::LicenceNotAccepted { .. }),
                "{flag:?} {interactive} {typed:?}"
            );
        }
    }
}
