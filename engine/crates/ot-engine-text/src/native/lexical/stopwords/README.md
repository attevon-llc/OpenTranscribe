# NLTK stopword lists

Byte-for-byte copies of NLTK's `stopwords` corpus (NLTK 3.10.4's data package), one file per
language, embedded in the engine by `native/lexical/mod.rs`. Written by
`scripts/engine_fixtures/gen_lexical_goldens.py`; do not edit by hand.

Source: the lists come from the Snowball project's stopword files as distributed in
`nltk_data` (`corpora/stopwords/README`: PostgreSQL's snowball stopword directory; Romanian from
arlc.ro; English, German, Kazakh, Nepali, Azerbaijani, Greek and Indonesian lists augmented or
added in nltk_data pull requests). Licence: nltk_data is distributed under the Apache License 2.0
with NLTK; the Snowball lists are BSD-3-Clause (https://snowballstem.org/license.html).
