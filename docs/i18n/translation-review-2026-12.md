# Translation review, December 2026: Arabic, Japanese, Korean and Chinese

Issue #1333 asked for a native-speaker review of the Arabic (`ar`), Japanese (`ja`), Korean (`ko`)
and Simplified Chinese (`zh`) interface copy. The owner chose an AI review instead. This note says
what that review did, what it changed and what it cannot promise.

## Method

This was an AI review, not a native-speaker review. Claude models compared every key in each of
the four locale files with the English source (`frontend/src/lib/i18n/locales/en.json`). They
looked up keys in `frontend/src` where the meaning depended on where the string renders.

Each locale was split into three parts of about 2,300 keys. Every line was read and checked for:

- wrong meaning, including the wrong sense of a UI word (a button label against a message);
- English left untranslated (product, vendor and protocol names, units and code stay in Latin script);
- terms that broke the glossary below;
- mixed register;
- `{{placeholder}}` names that did not match the English exactly;
- punctuation conventions for the language;
- short labels that had grown too long for a button.

Changes from the three parts were merged and checked again for consistency across the whole file.
Before commit, a script confirmed that every placeholder from the English is still present. The
one exception is the Arabic singular and dual forms, which state the number in words.
`npm run check:i18n` and the i18n vitest suite (`src/lib/i18n`) pass. No keys were added or removed.

## Register and punctuation

- Japanese: です/ます in sentences, noun phrases or bare verb stems for labels and buttons.
  Full-width punctuation in Japanese prose, ASCII inside code, URLs and Latin fragments.
- Korean: 합니다체 for statements, -세요 for requests and instructions, and 하시겠습니까? for
  confirmation questions (replacing the mixed -ㄹ까요?).
- Chinese: Simplified characters only, and the user is always addressed as 您. Full-width
  punctuation in Chinese prose.
- Arabic: Modern Standard Arabic with singular imperatives. The Arabic comma ، and question mark ؟
  are used in prose. Examples the user must type, such as synonym rules, keep the ASCII comma.
  Left-to-right tokens (percentages, environment variables, file names) are wrapped in LRI and PDI
  isolation marks, so `.env` cannot render as `env.`.

## Glossary

| English | Japanese | Korean | Chinese | Arabic |
|---|---|---|---|---|
| transcript, transcription | 文字起こし | 전사, 전사본 | 转录 | التفريغ النصي, النص المفرَّغ |
| speaker | 話者 | 화자 | 说话人 | المتحدث |
| speaker profile | 話者プロフィール | 화자 프로필 | 说话人档案 | ملف المتحدث |
| voiceprint | 声紋 | 음성 지문 | 声纹 | البصمة الصوتية |
| diarization | 話者分離 | 화자 분리 | 说话人分离 | فصل المتحدثين |
| upload | アップロード | 업로드 | 上传 | رفع |
| collection | コレクション | 컬렉션 | 合集 | مجموعة |
| tag | タグ | 태그 | 标签 | وسم |
| settings | 設定 | 설정 | 设置 | الإعدادات |
| summary | 要約 | 요약 | 摘要 | ملخص |
| model | モデル | 모델 | 模型 | النموذج |
| embedding | 埋め込み | 임베딩 | 嵌入 | التضمين |
| redaction | マスキング | 마스킹 | 脱敏 | الحجب |
| quarantine | 隔離 | 격리 | 隔离 | العزل |
| legal hold | 法的保全 | 법적 보존 | 法律保留 | التجميد القانوني |
| gallery | ギャラリー | 갤러리 | 媒体库 | المعرض |
| queue | キュー | 대기열 | 队列 | قائمة الانتظار |
| administrator | 管理者 | 관리자 | 管理员 | المسؤول |
| super admin | スーパー管理者 | 최고 관리자 | 超级管理员 | المسؤول الأعلى |
| chat | チャット | 채팅 | 聊天 (a conversation is 对话) | المحادثة |

GPU, LLM, API, ASR, OIDC, LDAP, SAML and URL stay in Latin script in Japanese, Korean and Chinese.
Arabic keeps GPU, LLM and API in Latin script. It writes out ASR and MFA in Arabic, which is
consistent across the file.

## Changes per locale

| Locale | Keys changed | Keys in file |
|---|---|---|
| Arabic | 480 | 7,336 |
| Chinese | 447 | 6,891 |
| Japanese | 302 | 6,891 |
| Korean | 165 | 6,891 |

The main kinds of change:

- **Arabic:** plural families that used one form for every number now have real singular, dual,
  3 to 10, 11 to 99 and 100+ forms. "Transcription" was written as النسخ (copying) in many
  places. "Quarantine" and "takedown" were rendered as removal or redaction. Several strings had
  unisolated `SMTP_*` names that displayed reversed.
- **Chinese:** some strings described a different feature or swapped messages between keys. This
  affected audio extraction, the CSV export header and the summary retry messages. Speaker,
  collection, redaction and transcription each had three to five competing terms. ASCII
  punctuation sat in Chinese prose, and 你 was mixed with 您.
- **Japanese:** some strings described a different feature (audio extraction). Quarantine was
  translated as deletion. スピーカー, ボイスプリント and ダイアライゼーション were used against the
  glossary. Half-width punctuation sat in Japanese prose.
- **Korean:** quarantine was mixed up with takedown, and takedown with deletion. Live
  transcription was called 받아쓰기 (dictation). Voiceprint had three competing terms. Redaction
  was 가림 in some places, and the register was mixed in confirmation questions.

Where a sentence quoted a button by name, it now uses the button's real label. Before the review
this was wrong in all four locales: for example, the login banner told users to click a label
that did not exist.

## Known limits

- An AI model wrote this review. A native speaker may still find unidiomatic wording, especially
  in long help texts and in Arabic plural and agreement forms. Native review remains welcome, and
  the glossary above is the place to start.
- The review fixed errors, not style preferences. Variants that are both correct were left alone,
  for example Korean 공급자 and 제공업체 for "provider", or Chinese 认证 and 身份验证.
- Length was judged from the text, not measured in a browser. Buttons were not checked visually
  in these four locales.
- Where the old translation described behaviour that the English does not mention, the English
  was followed. If the English is incomplete, a few strings will need a second pass once the
  English is corrected. Examples are `speakers.delete.message` and `speakers.promote.description`.
- Arabic right-to-left layout: physical CSS properties in the chat screens were converted to
  logical ones in the same branch. The rest of the app was not inspected screen by screen in
  Arabic.
