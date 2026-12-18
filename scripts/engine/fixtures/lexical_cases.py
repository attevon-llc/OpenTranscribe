"""Input cases of the engine's lexical goldens (``gen_lexical_goldens.py``).

Word tokens: the shapes the Penn Treebank rules of ``nltk.word_tokenize`` decide (clitics,
quotes, brackets, dashes, currency, abbreviations, line ends) and every text of the sentence
goldens, so the tokenizer is held to NLTK on real paragraphs and a lecture-length transcript.
Stems: the stopword list of each Snowball language, the words of that language's paragraph, and
the case and shape edges a stemmer meets (capitals, apostrophes, digits, very short words).
The texts are written for these files; they are not transcripts of anyone.
"""

from __future__ import annotations

import re

from sentence_cases import all_cases

#: Penn Treebank shapes, one sentence or two each.
TOKEN_CASES: dict[str, str] = {
    'contractions': "I can't go, but they won't. She's here; we'd gone and you'll see. It's fine.",
    'macintyre': "I cannot, gonna, gotta, gimme, lemme, wanna; d'ye know? More'n enough. 'Tis and 'Twas.",
    'double_quotes': 'He said "stop" and she replied "no." Then "maybe," he said.',
    'single_quotes': "'Hello,' she said. 'It's the 'best' one' he said. ''Nested'' quotes.",
    'unicode_quotes': '“Curly” and ‘single’ and «chevron» and „down“ quotes.',
    'brackets': 'Items (first), [second], {third} and <fourth> are listed (see (a) and [b]).',
    'dashes': 'Wait -- what? A long—dash and a figure‒dash, an en–dash and a bar―.',
    'currency_numbers': 'It cost $3.88 (roughly 3,36 euros) in New York, i.e. 5% off; call 555-0100 at 5:30 p.m.',
    'abbreviations': 'Dr. Smith met Mr. Jones in the U.S. on Jan. 5th. Then St. Louis, e.g. Mo.',
    'ellipsis': 'Well... maybe. Or perhaps so.... Who knows?! Really?!',
    'symbols': 'Mail me@example.com #tag @user & co; 50% * 2 = 100; a;b:c, d: e.',
    'colon_comma_end': 'Items: one, two,',
    'trailing_period_quote': 'He said "go." and left.',
    'trailing_newline': 'One sentence.\n',
    'embedded_newlines': 'Good muffins cost $3.88\nin New York.  Please buy me\ntwo of them.\nThanks.',
    'final_period_brackets': 'See the end (really).',
    'apostrophe_end': "the dogs' bones and the boys' toys ' end",
    'whatcha': "whaddya whatcha 'tis 'twas",
    'tabs_and_nbsp': 'one\ttwo three　four five.',
    'cjk': '今天天气很好。我们去公园。',
    'empty': '',
    'spaces': '   ',
    'one_char': '.',
}

#: Words every stemmer gets, whatever the language.
EDGE_WORDS = [
    'Running',
    'RUNNING',
    'running',
    'Happiness',
    "don't",
    "it's",
    "O'Neil",
    'a',
    'I',
    '5th',
    '3.14',
    'x2',
    'e-mail',
    'rock’n’roll',
    'café',
    'Straße',
    'İstanbul',
    '',
]  # fmt: skip -- hand-aligned layout kept for readability

#: ISO 639-1 to Snowball name for the languages NLTK's ``SnowballStemmer`` has.
SNOWBALL = {
    'ar': 'arabic',
    'da': 'danish',
    'nl': 'dutch',
    'en': 'english',
    'fi': 'finnish',
    'fr': 'french',
    'de': 'german',
    'hu': 'hungarian',
    'it': 'italian',
    'no': 'norwegian',
    'pt': 'portuguese',
    'ro': 'romanian',
    'ru': 'russian',
    'es': 'spanish',
    'sv': 'swedish',
}  # fmt: skip -- hand-aligned layout kept for readability

#: Languages whose NLTK stemmer is not the Snowball algorithm the engine runs. NLTK's Arabic
#: stemmer is its own port with early returns (a word in the stopword list or of two letters is
#: returned unnormalised, hamza forms differ), so 141 of 160 checked words stem differently from
#: the Snowball project's Arabic stemmer in `rust-stemmers`. The engine serves the Snowball one.
NOT_NLTK_EXACT = frozenset({'arabic'})

_WORD = re.compile(r'\w+', re.UNICODE)


def token_cases() -> list[tuple[str, str]]:
    """Every word-token case in a fixed order: the Treebank shapes, then the sentence goldens."""
    cases = list(TOKEN_CASES.items())
    cases += [(f'sentences_{name}', text) for name, _lang, text in all_cases()]
    return cases


def stem_words(language: str, stopwords: list[str]) -> list[str]:
    """The words one language's stemmer is checked on: a list in a fixed order, no duplicates."""
    words = [*stopwords, *EDGE_WORDS]
    for name, lang, text in all_cases():
        if SNOWBALL.get(lang or '') == language or (
            language == 'english' and name.startswith('karpathy')
        ):
            words += _WORD.findall(text)
            words += [w.capitalize() for w in _WORD.findall(text)[:50]]
    if language == 'hungarian':
        # Latin-1 look-alikes of o/u with double acute (õ, û) in NLTK's list: not Hungarian letters.
        words = [w for w in words if not set(w) & set('õû')]
    if language == 'russian':
        # NLTK's Russian port rewrites Latin letters inside a word that holds a typographic
        # apostrophe or a combining dot (a defect of that port, not Snowball): not Russian input.
        words = [w for w in words if not set(w) & set('’İ')]
    return list(dict.fromkeys(words))
