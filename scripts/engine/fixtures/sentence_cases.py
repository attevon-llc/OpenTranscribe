"""Input cases of the engine's search sentence splitter goldens (``gen_sentence_goldens.py``).

Every case is ``(name, language, text)``. ``language`` is what the chunker passes: an ISO 639-1
code, or ``None`` when the caller does not know it. The texts are written for this file; they
are not transcripts of anyone. They cover what decides a boundary in each of the 18 languages
NLTK ships a ``punkt_tab`` model for (abbreviations, initials, decimals, quotes, ellipses,
questions), the scripts the splitter hands to its regex instead of punkt (CJK, Thai, Devanagari),
and the shapes of the transcripts chunked in practice (long single-speaker turns).
"""

from __future__ import annotations

import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
KARPATHY = REPO / 'backend' / 'tests' / 'fixtures' / 'boundary' / 'karpathy_10m.ref.words.json'

#: One paragraph per punkt language; each has at least one abbreviation and one number.
PUNKT_LANGUAGES: dict[str, str] = {
    'cs': (
        'Pan Dr. Novák přišel v 9.30 hod. na poradu. Řekl, že rozpočet činí 3,5 mil. Kč. '
        'Je to dost? Podle prof. Svobody ne! Schůzka skončila ve 12 h. Potom jsme šli na oběd... '
        'Příští týden se sejdeme znovu.'
    ),
    'da': (
        'Hr. Jensen kom kl. 9.30 til mødet. Han sagde, at budgettet er 3,5 mio. kr. Er det nok? '
        'Ifølge dr. Hansen er det ikke. Mødet sluttede ved 12-tiden. Bagefter spiste vi frokost... '
        'Vi mødes igen i næste uge.'
    ),
    'nl': (
        'Dhr. De Vries kwam om 9.30 uur naar de vergadering. Hij zei dat het budget 3,5 mln. euro '
        'is. Is dat genoeg? Volgens dr. Jansen niet! De vergadering eindigde om 12 uur. Daarna '
        'aten we lunch... Volgende week zien we elkaar weer.'
    ),
    'en': (
        'Dr. Smith arrived at 9:30 a.m. for the meeting. He said the budget is $3.5 million. '
        'Is that enough? According to Prof. Jones, it is not! The meeting ended at noon. '
        'We had lunch afterwards... Next week we meet again, e.g. on Tuesday. U.S. officials '
        'agreed. "Fine," she said. "Let us go." Mr. A. B. Carter left.'
    ),
    'et': (
        'Dr. Tamm saabus kell 9.30 koosolekule. Ta ütles, et eelarve on 3,5 mln. eurot. Kas see '
        'on piisav? Prof. Kase arvates mitte! Koosolek lõppes keskpäeval. Pärast sõime lõunat... '
        'Järgmisel nädalal kohtume uuesti.'
    ),
    'fi': (
        'Tri Virtanen saapui kello 9.30 kokoukseen. Hän sanoi, että budjetti on 3,5 milj. euroa. '
        'Riittääkö se? Prof. Korhosen mukaan ei! Kokous päättyi keskipäivällä. Sen jälkeen '
        'söimme lounasta... Ensi viikolla tapaamme uudelleen.'
    ),
    'fr': (
        'M. Dupont est arrivé à 9 h 30 pour la réunion. Il a dit que le budget est de 3,5 M€. '
        'Est-ce suffisant ? Selon le Dr Martin, non ! La réunion s’est terminée à midi. '
        'Nous avons déjeuné ensuite... La semaine prochaine, nous nous reverrons, p. ex. mardi. '
        '« Très bien », a-t-elle dit. « Allons-y. »'
    ),
    'de': (
        'Herr Dr. Müller kam um 9.30 Uhr zur Besprechung. Er sagte, das Budget betrage 3,5 Mio. '
        'Euro. Ist das genug? Laut Prof. Schmidt nicht! Die Sitzung endete mittags. Danach aßen '
        'wir zu Mittag... Nächste Woche treffen wir uns wieder, z. B. am Dienstag. Das ist '
        'u. a. wichtig.'
    ),
    'el': (
        'Ο κ. Παπαδόπουλος έφτασε στις 9.30 στη σύσκεψη. Είπε ότι ο προϋπολογισμός είναι 3,5 εκ. '
        'ευρώ. Είναι αρκετό; Σύμφωνα με τον Δρ. Γεωργίου, όχι! Η σύσκεψη τελείωσε το μεσημέρι. '
        'Μετά φάγαμε... Την επόμενη εβδομάδα θα ξανασυναντηθούμε.'
    ),
    'it': (
        'Il sig. Rossi è arrivato alle 9.30 alla riunione. Ha detto che il budget è di 3,5 mln. '
        'di euro. È abbastanza? Secondo il dott. Bianchi, no! La riunione è finita a mezzogiorno. '
        'Poi abbiamo pranzato... La settimana prossima ci rivedremo, ad es. martedì.'
    ),
    'no': (
        'Hr. Hansen kom kl. 9.30 til møtet. Han sa at budsjettet er 3,5 mill. kroner. Er det nok? '
        'Ifølge dr. Olsen er det ikke det! Møtet sluttet ved tolvtiden. Etterpå spiste vi lunsj... '
        'Neste uke møtes vi igjen, f.eks. på tirsdag.'
    ),
    'pl': (
        'Pan dr Kowalski przyszedł o godz. 9.30 na spotkanie. Powiedział, że budżet wynosi 3,5 '
        'mln zł. Czy to wystarczy? Według prof. Nowaka nie! Spotkanie zakończyło się w południe. '
        'Potem zjedliśmy obiad... W przyszłym tygodniu spotkamy się znowu, np. we wtorek.'
    ),
    'pt': (
        'O Sr. Silva chegou às 9h30 para a reunião. Disse que o orçamento é de 3,5 mi. de euros. '
        'É suficiente? Segundo a Dra. Costa, não! A reunião terminou ao meio-dia. Depois '
        'almoçámos... Na próxima semana voltamos a encontrar-nos, p. ex. na terça.'
    ),
    'ru': (
        'Г-н Иванов пришёл в 9.30 на совещание. Он сказал, что бюджет составляет 3,5 млн руб. '
        'Этого достаточно? По мнению проф. Петрова, нет! Совещание закончилось в полдень. '
        'Потом мы пообедали... На следующей неделе мы встретимся снова, напр. во вторник. '
        'Т. е. всё решено.'
    ),
    'sl': (
        'G. Novak je prišel ob 9.30 na sestanek. Rekel je, da proračun znaša 3,5 mio. evrov. Je to '
        'dovolj? Po mnenju prof. Kovača ne! Sestanek se je končal opoldne. Nato smo kosili... '
        'Naslednji teden se spet dobimo, npr. v torek.'
    ),
    'es': (
        'El Sr. García llegó a las 9:30 a la reunión. Dijo que el presupuesto es de 3,5 M de euros. '
        '¿Es suficiente? Según la Dra. López, ¡no! La reunión terminó a mediodía. Luego almorzamos'
        '... La semana próxima nos veremos otra vez, p. ej. el martes.'
    ),
    'sv': (
        'Hr. Andersson kom kl. 9.30 till mötet. Han sa att budgeten är 3,5 mkr. Är det nog? '
        'Enligt dr. Svensson är det inte det! Mötet slutade vid tolv. Efteråt åt vi lunch... '
        'Nästa vecka ses vi igen, t.ex. på tisdag.'
    ),
    'tr': (
        'Dr. Yılmaz saat 9.30’da toplantıya geldi. Bütçenin 3,5 milyon TL olduğunu söyledi. '
        'Bu yeterli mi? Prof. Demir’e göre hayır! Toplantı öğlen bitti. Sonra yemek yedik... '
        'Gelecek hafta tekrar görüşeceğiz, örn. salı günü.'
    ),
}

#: Languages no punkt model exists for, and the scripts the splitter treats on their own.
OTHER_SCRIPTS: dict[str, tuple[str | None, str]] = {
    'zh': ('zh', '团队在星期二发布了产品。达娜提出了一个担忧！我们同意重新审视这个问题？好的。'),
    'zh_none': (None, '团队在星期二发布了产品。达娜提出了一个担忧。我们同意重新审视这个问题。'),
    'ja': (
        'ja',
        'チームは火曜日に出荷しました。ダナが懸念を提起しました。我々は再検討に同意した。',
    ),
    'ja_spaces': ('ja', 'チームは出荷しました。 ダナが懸念を提起しました。\n我々は同意した。'),
    'ko': (
        'ko',
        '팀은 화요일에 출시했습니다. 다나가 우려를 제기했습니다. 우리는 재검토하기로 했습니다.',
    ),
    'ar': ('ar', 'أطلق الفريق يوم الثلاثاء. أثارت دانا مخاوف. اتفقنا على إعادة النظر.'),
    'hi': ('hi', 'टीम ने मंगलवार को शिप किया। दाना ने चिंता जताई। हम इसकी समीक्षा करने पर सहमत हुए।'),
    'hi_none': (None, 'टीम ने मंगलवार को शिप किया। दाना ने चिंता जताई॥ हम सहमत हुए।'),
    'th': ('th', 'ทีมส่งมอบเมื่อวันอังคาร ดาน่าแสดงความกังวล เราตกลงที่จะทบทวนเรื่องนี้'),
    'th_dot': ('th', 'ทีมส่งมอบแล้ว. ดาน่าแสดงความกังวล! เราตกลง?'),
    'unmapped_latin': ('xx', 'Dr. Smith went home. He ran. It was 3.14 miles. Next?'),
    'unmapped_latin_ellipsis': ('xx', 'Wait… Then it ended‥ Done.'),
    'unknown_language': (None, 'Dr. Smith went home. He ran. It was 3.14 miles.'),
    'english_label_on_chinese': ('en', '团队在星期二发布了产品。达娜提出了一个担忧。'),
    'german_label_on_japanese': ('de', 'チームは出荷しました。ダナが懸念を提起しました。'),
    'mixed_en_zh': ('xx', 'The team shipped. 团队发布了产品。 We agreed.'),
    'regex_whitespace_kinds': ('zh', '第一句。  第二句。\x1c第三句。　第四句！\n\n第五句？'),
    'regex_latin_after_cjk': (None, 'Hello. World! 你好。再见. Bye?'),
    'regex_only_terminators': (None, '。。。 ！！'),
    'regex_leading_whitespace': (None, '  \n 你好。 再见。  '),
}

#: Boundary shapes shared by every language.
EDGE_CASES: dict[str, tuple[str | None, str]] = {
    'empty': ('en', ''),
    'blank': ('en', '  \n\t '),
    'one_word': ('en', 'Hello'),
    'no_terminator': ('en', 'there is no full stop in this text at all'),
    'trailing_space': ('en', 'One. Two.  \n'),
    'leading_space': ('en', '  \n One. Two.'),
    'ellipsis_then_lower': ('en', 'Well... maybe not. Or perhaps so.'),
    'ellipsis_then_upper': ('en', 'Well... Maybe not. Or perhaps so.'),
    'closing_quote': ('en', 'He said "stop." Then he left.'),
    'parenthesis': ('en', '(See above.) Next one. [Also this.] Last.'),
    'decimals_and_urls': ('en', 'See www.example.com. It costs 3.50 now. Version 2.0.1 is out.'),
    'initials': ('en', 'J. R. R. Tolkien wrote it. Then C. S. Lewis read it.'),
    'multiple_spaces': ('en', 'One.    Two.\n\nThree.\tFour.'),
    'emoji_before_boundary': ('en', 'Great job \U0001f600. Next \U0001f680 one. Done.'),
    'combining_marks': ('fr', 'Café ouvert. Très bien. Merci.'),
    'turkish_dotted_i': ('tr', 'İstanbul büyük. Ilık hava. ışık yandı. İyi günler.'),
    'greek_question': ('el', 'Τι κάνεις; Είμαι καλά. Εσύ;'),
    'nbsp_and_unicode_space': ('en', 'One. Two. Three.　Four.'),
    'newline_only_separator': ('en', 'One.\nTwo.\nThree.'),
    'long_digits': ('en', 'Call 555.0100. Then 5 p.m. Fine.'),
}


def karpathy_documents(size: int = 3000, count: int = 4) -> list[tuple[str, str | None, str]]:
    """Long English documents from the hand-labelled Karpathy words, as a chunker sees a turn.

    The turns of the first ten minutes are joined in order; ``count`` consecutive windows of about
    ``size`` characters (cut at a turn boundary) are returned, then the whole transcript as one
    text, so a boundary decision is checked at the scale of a lecture and not only of a paragraph.
    """
    words = json.loads(KARPATHY.read_text(encoding='utf-8'))
    turns: list[tuple[str, str]] = []
    for word in words:
        if turns and turns[-1][0] == word['speaker']:
            turns[-1] = (word['speaker'], turns[-1][1] + word['word'])
        else:
            turns.append((word['speaker'], word['word']))
    docs: list[str] = ['']
    for _, text in turns:
        if len(docs[-1]) >= size:
            docs.append('')
        docs[-1] += text.strip() + ' '
    cases: list[tuple[str, str | None, str]] = [
        (f'karpathy_window_{i}', 'en', d.strip()) for i, d in enumerate(docs[:count])
    ]
    cases.append(('karpathy_whole', 'en', ' '.join(d.strip() for d in docs)))
    return cases


def all_cases() -> list[tuple[str, str | None, str]]:
    """Every case, in a fixed order."""
    cases: list[tuple[str, str | None, str]] = [
        (f'lang_{code}', code, text) for code, text in PUNKT_LANGUAGES.items()
    ]
    # The same text with no language, and with the English model forced, for the languages
    # whose abbreviations differ from English: the model choice must follow the label.
    cases += [(f'lang_{code}_unlabelled', None, text) for code, text in PUNKT_LANGUAGES.items()]
    cases += [(f'lang_{code}_as_en', 'en', text) for code, text in PUNKT_LANGUAGES.items()]
    cases += [(f'script_{name}', lang, text) for name, (lang, text) in OTHER_SCRIPTS.items()]
    cases += [(f'edge_{name}', lang, text) for name, (lang, text) in EDGE_CASES.items()]
    cases += karpathy_documents()
    return cases
