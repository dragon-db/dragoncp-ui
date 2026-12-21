#!/usr/bin/env python3
"""
Track names a person wants to see, from the names releases ship with.

Releases fill track names with credits and adverts: the release group
(`[GROUP] English`, `Signs & Songs@GROUP`), the encoder (`Encoded by …`),
a site (`… @ example.tv`, `example.me`). Jellyfin shows the name as the
track's title, so the junk ends up in every player menu. This module works
out the new name for one track; it never touches a file.

Three ways to name a track:

* **clean** keeps what the name says about the track (`SDH`, `Forced`,
  `Brazilian`, `Commentary by the director`) and drops the credits, sites and
  the words the operator ticked.
* **rewrite** builds the name from what the track is: `English`,
  `English (SDH)`, `Portuguese (Brazil)`, `Japanese 2.0`.
* **clear** removes the name, so the player names the track itself.

Pure functions only, so every rule is tested without a file.
"""

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

# ------------------------------------------------------------------ languages

#: ISO 639-1 and 639-2 (both forms) to the English name.
LANGUAGE_NAMES: Dict[str, str] = {}
for _names, _codes in (
    ('English', 'en eng'), ('Japanese', 'ja jpn'), ('German', 'de ger deu'),
    ('French', 'fr fre fra'), ('Spanish', 'es spa'), ('Italian', 'it ita'),
    ('Portuguese', 'pt por'), ('Russian', 'ru rus'), ('Chinese', 'zh chi zho'),
    ('Korean', 'ko kor'), ('Dutch', 'nl dut nld'), ('Swedish', 'sv swe'),
    ('Norwegian', 'no nor'), ('Norwegian Bokmål', 'nb nob'), ('Norwegian Nynorsk', 'nn nno'),
    ('Danish', 'da dan'), ('Finnish', 'fi fin'), ('Polish', 'pl pol'),
    ('Czech', 'cs cze ces'), ('Hungarian', 'hu hun'), ('Greek', 'el gre ell'),
    ('Turkish', 'tr tur'), ('Arabic', 'ar ara'), ('Hebrew', 'he heb'),
    ('Hindi', 'hi hin'), ('Thai', 'th tha'), ('Vietnamese', 'vi vie'),
    ('Indonesian', 'id ind'), ('Malay', 'ms may msa'), ('Ukrainian', 'uk ukr'),
    ('Romanian', 'ro rum ron'), ('Bulgarian', 'bg bul'), ('Croatian', 'hr hrv'),
    ('Serbian', 'sr srp'), ('Slovak', 'sk slo slk'), ('Slovenian', 'sl slv'),
    ('Estonian', 'et est'), ('Latvian', 'lv lav'), ('Lithuanian', 'lt lit'),
    ('Icelandic', 'is ice isl'), ('Persian', 'fa per fas'), ('Tamil', 'ta tam'),
    ('Telugu', 'te tel'), ('Kannada', 'kn kan'), ('Malayalam', 'ml mal'),
    ('Bengali', 'bn ben'), ('Marathi', 'mr mar'), ('Tagalog', 'tl tgl'),
    ('Filipino', 'fil'), ('Catalan', 'ca cat'), ('Basque', 'eu baq eus'),
    ('Galician', 'gl glg'), ('Welsh', 'cy wel cym'), ('Urdu', 'ur urd'),
    ('Punjabi', 'pa pan'), ('Gujarati', 'gu guj'), ('Odia', 'or ori'),
    ('Sinhala', 'si sin'), ('Nepali', 'ne nep'), ('Khmer', 'km khm'),
    ('Lao', 'lo lao'), ('Burmese', 'my bur mya'), ('Mongolian', 'mn mon'),
    ('Georgian', 'ka geo kat'), ('Armenian', 'hy arm hye'), ('Albanian', 'sq alb sqi'),
    ('Macedonian', 'mk mac mkd'), ('Bosnian', 'bs bos'), ('Irish', 'ga gle'),
    ('Afrikaans', 'af afr'), ('Swahili', 'sw swa'), ('Zulu', 'zu zul'),
    ('Amharic', 'am amh'), ('Yiddish', 'yi yid'), ('Latin', 'la lat'),
    ('Esperanto', 'eo epo'), ('Kazakh', 'kk kaz'), ('Uzbek', 'uz uzb'),
    ('Azerbaijani', 'az aze'), ('Tatar', 'tt tat'), ('Belarusian', 'be bel'),
    ('Luxembourgish', 'lb ltz'), ('Faroese', 'fo fao'), ('Maltese', 'mt mlt'),
    ('Cantonese', 'yue'), ('Mandarin', 'cmn'), ('Assamese', 'as asm'),
    ('Kurdish', 'ku kur'), ('Pashto', 'ps pus'), ('Somali', 'so som'),
    ('Hausa', 'ha hau'), ('Yoruba', 'yo yor'), ('Maori', 'mi mao mri'),
):
    for _code in _codes.split():
        LANGUAGE_NAMES[_code] = _names

#: Codes that name no language.
NO_LANGUAGE = frozenset({'', 'und', 'zxx', 'mis', 'mul', 'qaa'})

#: Regional variants worth naming, by the IETF subtag that marks them.
_REGION_TAGS: Dict[str, Dict[str, str]] = {
    'Spanish': {'419': 'Latin America', 'mx': 'Latin America', 'ar': 'Latin America',
                'co': 'Latin America', 'us': 'Latin America', 'es': 'Spain'},
    'Portuguese': {'br': 'Brazil', 'pt': 'Portugal'},
    'French': {'ca': 'Canada', 'fr': 'France', 'be': 'Belgium', 'ch': 'Switzerland'},
    'Chinese': {'hant': 'Traditional', 'tw': 'Traditional', 'hk': 'Hong Kong',
                'mo': 'Traditional', 'hans': 'Simplified', 'cn': 'Simplified',
                'sg': 'Simplified'},
    'English': {'gb': 'UK', 'us': 'US', 'in': 'India', 'au': 'Australia'},
    'German': {'at': 'Austria', 'ch': 'Switzerland'},
    'Arabic': {'sa': 'Saudi Arabia', 'eg': 'Egypt', 'ae': 'UAE'},
}

#: The same variants, as releases spell them in the track name.
_REGION_WORDS: Tuple[Tuple[str, str, str], ...] = (
    # (language, words in the name, region)
    ('Spanish', r'latin(?:o|\s*american?)|latam|la\s*spanish|mexic\w*', 'Latin America'),
    ('Spanish', r'castilian|european|spain|castellano|españa', 'Spain'),
    ('Portuguese', r'brazil\w*|brasil\w*|pt-?br', 'Brazil'),
    ('Portuguese', r'european|portugal', 'Portugal'),
    ('French', r'canad\w*|qu[ée]b[ée]c\w*|vfq', 'Canada'),
    ('French', r'parisian|france|vff', 'France'),
    ('Chinese', r'traditional|繁\w*|cht', 'Traditional'),
    ('Chinese', r'simplified|简\w*|chs', 'Simplified'),
    ('Chinese', r'hong\s*kong', 'Hong Kong'),
    ('Chinese', r'cantonese', 'Cantonese'),
    ('Chinese', r'mandarin', 'Mandarin'),
    ('Arabic', r'saudi(?:\s*arabia)?', 'Saudi Arabia'),
    ('English', r'\bindia\b', 'India'),
)


def base_language(track: Dict[str, Any]) -> Optional[str]:
    """The track's language as an English name, or None when it names none."""
    raw = (track.get('language_ietf') or track.get('language') or '').strip().lower()
    first = re.split(r'[-_]', raw)[0] if raw else ''
    if first in NO_LANGUAGE:
        # An IETF tag of `und` can still sit beside a real ISO code.
        other = (track.get('language') or '').strip().lower()
        if other and other not in NO_LANGUAGE:
            return LANGUAGE_NAMES.get(other)
        return None
    return LANGUAGE_NAMES.get(first)


def region_of(track: Dict[str, Any], language: Optional[str]) -> Optional[str]:
    """The variant the IETF tag says, else the one the old name says."""
    if not language:
        return None
    tags = (track.get('language_ietf') or '').lower().split('-')[1:]
    known = _REGION_TAGS.get(language, {})
    for tag in tags:
        if tag in known:
            return known[tag]
    name = (track.get('name') or '').lower()
    for lang, words, region in _REGION_WORDS:
        if lang == language and re.search(rf'(?<!\w)(?:{words})(?!\w)', name):
            return region
    return None


# ------------------------------------------------------------------ what a track is

_SDH = re.compile(r'(?<![a-z])(?:sdh|cc|hi|hearing[\s-]*impaired|closed[\s-]*captions?)(?![a-z])', re.I)
_FORCED = re.compile(r'(?<![a-z])(?:forced|foreign\s*parts?|non[\s-]*english)(?![a-z])', re.I)
_SIGNS = re.compile(r'(?<![a-z])(?:signs?(?:\s*(?:&|and|/|\+)\s*songs?)?|songs?\s*(?:&|and|/|\+)\s*signs?)'
                    r'(?![a-z])', re.I)
_SONGS = re.compile(r'(?<![a-z])(?:songs?|lyrics|karaoke)(?![a-z])', re.I)
_COMMENTARY = re.compile(r'(?<![a-z])commentary(?![a-z])', re.I)
_DESCRIPTION = re.compile(r'(?<![a-z])(?:descriptive|audio\s*description|described|'
                          r'visually[\s-]*impaired|\bad\b)(?![a-z])', re.I)
_HONORIFICS = re.compile(r'(?<![a-z])honorifics?(?![a-z])', re.I)
_DUB = re.compile(r'(?<![a-z])(?:dubtitles?|dub|dubbed)(?![a-z])', re.I)


def descriptors(track: Dict[str, Any]) -> List[str]:
    """
    What sets this track apart from others in its language, in a fixed order.

    From the flags first, then from the words in the old name, so a
    `Signs & Songs` subtitle stays one after a rewrite.
    """
    name = track.get('name') or ''
    kind = track.get('type')
    out: List[str] = []
    if kind == 'subtitles':
        signs = bool(_SIGNS.search(name))
        # A signs-and-songs track is forced by nature; one word says it.
        if not signs and (track.get('forced') or _FORCED.search(name)):
            out.append('Forced')
        if signs:
            out.append('Signs & Songs')
        elif _SONGS.search(name) and 'Forced' not in out:
            out.append('Songs')
        if track.get('hearing_impaired') or _SDH.search(name):
            out.append('SDH')
        if _HONORIFICS.search(name):
            out.append('Honorifics')
        if _DUB.search(name):
            out.append('Dub')
    if track.get('commentary') or _COMMENTARY.search(name):
        out.append('Commentary')
    if kind == 'audio' and (track.get('visual_impaired') or _DESCRIPTION.search(name)):
        out.append('Audio Description')
    return out


def subtitle_kind(track: Dict[str, Any]) -> str:
    """forced / signs / sdh / commentary / full: how removal groups a subtitle."""
    found = descriptors(track)
    if 'Signs & Songs' in found or 'Songs' in found:
        return 'signs'
    if 'Forced' in found:
        return 'forced'
    if 'Commentary' in found:
        return 'commentary'
    if 'SDH' in found:
        return 'sdh'
    return 'full'


SUBTITLE_KIND_LABELS = {
    'full': 'Full', 'forced': 'Forced', 'signs': 'Signs & Songs', 'sdh': 'SDH',
    'commentary': 'Commentary',
}

_CHANNELS = {1: '1.0', 2: '2.0', 3: '2.1', 6: '5.1', 7: '6.1', 8: '7.1'}


def rewrite(track: Dict[str, Any], *, channels: bool = False) -> Optional[str]:
    """
    The name built from what the track is: `English`, `English (SDH)`,
    `Spanish (Latin America, Forced)`, `Japanese 2.0`.

    None when the track's language is unknown: a rewrite would say
    "Unknown", which is worse than what the release wrote. The caller then
    cleans the old name instead.
    """
    language = base_language(track)
    if not language:
        return None
    parts = [p for p in [region_of(track, language)] if p]
    parts += descriptors(track)
    name = language
    if channels and track.get('type') == 'audio' and track.get('channels'):
        name += ' ' + _CHANNELS.get(track['channels'], f"{track['channels']}ch")
    if parts:
        name += f" ({', '.join(parts)})"
    return name


# ------------------------------------------------------------------ cleaning

_TLDS = ('com|net|org|me|tv|to|in|cc|io|co|xyz|info|club|site|link|ws|ru|se|nl|lol|vip|'
         'pro|top|is|li|eu|uk|ag|am|bz|ch|cx|gg|la|lt|lu|lv|md|mn|nu|pw|sh|st|su|tk|tw|vc|'
         'fun|online|live|biz|one|moe|cx|re|si|ms|ac|ly|to')
_DOMAIN = (r'(?:https?://)?(?:www\.)?[a-z0-9][a-z0-9_-]*(?:\.[a-z0-9_-]+)*'
           rf'\.(?:{_TLDS})(?![a-z0-9])(?:/\S*)?')
_URL = re.compile(_DOMAIN, re.I)
#: `uploader @ example.tv`: the uploader and the site are one credit.
_AT_SITE = re.compile(rf'[^\s|\[\](){{}}]+\s*@\s*{_DOMAIN}', re.I)
#: `Signs & Songs@GROUP`, `… @ GROUP`: a credit after an at sign.
_AT_CREDIT = re.compile(r'\s*@\s*(?!\d)[^\s|\[\](){}]+', re.I)
#: `Encoded by X`, `Presented By X`, `BDRip by X`, `Remux by X`: to the end.
_CREDIT = re.compile(
    r'(?<![a-z])(?:(?:re-?)?encod(?:ed|e)|presented|ripped|(?:re)?muxed|remux|uploaded|'
    r'released|compressed|brought\s+to\s+you|bd-?rip|web-?rip|rip|subbed|timed|'
    r'typeset|translated|provided)\s+by(?![a-z]).*$',
    re.I)
#: A name that is only a credit: `By X`.
_LEADING_BY = re.compile(r'^\s*by\s+\S.*$', re.I)

_SEPARATORS = ' -|~/\\:;,._+'
_BRACKETS = (('[', ']'), ('(', ')'), ('{', '}'), ('【', '】'), ('「', '」'))


def _word_pattern(word: str) -> str:
    """A ticked word, matched whole: `GRP` in `[GRP]`, never in `GRPS`."""
    return rf'(?<![\w]){re.escape(word.strip())}(?![\w])'


def _tidy(name: str) -> str:
    """Empty brackets, doubled separators and stray separators at either end."""
    previous = None
    while previous != name:
        previous = name
        for left, right in _BRACKETS:
            name = re.sub(rf'{re.escape(left)}[\s{re.escape(_SEPARATORS)}]*{re.escape(right)}',
                          ' ', name)
        # `English |  | SDH` -> `English | SDH`; `A - - B` -> `A - B`.
        name = re.sub(r'(\s[|~/\\-])(?:\s*[|~/\\-])+(?=\s)', r'\1', name)
        name = re.sub(r'\s{2,}', ' ', name)
        name = name.strip(_SEPARATORS + ' \t')
        # What is left is one bracket: `[AAC 2.0]` reads better as `AAC 2.0`.
        for left, right in _BRACKETS:
            if name.startswith(left) and name.endswith(right) and \
                    name.count(left) == 1 and name.count(right) == 1:
                name = name[1:-1].strip()
        # A bracket opened and never closed after the cut.
        for left, right in _BRACKETS:
            if name.count(left) != name.count(right):
                if name.endswith(left):
                    name = name[:-1]
                if name.startswith(right):
                    name = name[1:]
    return name.strip()


def clean(name: Optional[str], words: Iterable[str] = ()) -> Optional[str]:
    """
    The name without credits, sites and the ticked words; None when nothing
    worth keeping is left.

    A ticked word goes with the brackets around it (`[GROUP] English` ->
    `English`) and with an at sign before it (`Signs & Songs@GROUP`).
    Words that describe the track (`SDH`, `Forced`, `Commentary by the
    director`) are never touched unless ticked.
    """
    if not name:
        return None
    text = name
    # `uploader @ example.tv` goes whole; `English Dub @ example.tv` keeps `Dub`.
    text = _AT_SITE.sub(lambda m: ' ' + _credit_word(m.group(0)), text)
    text = _URL.sub(' ', text)
    text = _AT_CREDIT.sub(' ', text)
    text = _CREDIT.sub(' ', text)
    text = _LEADING_BY.sub(' ', text)
    ticked = sorted({w.strip() for w in words if w and w.strip()}, key=len, reverse=True)
    patterns = [re.compile(_word_pattern(word), re.I) for word in ticked]
    if patterns:
        text = _drop_ticked_brackets(text, patterns)
        for pattern in patterns:
            text = pattern.sub(' ', text)
    text = _tidy(text)
    return text or None


def _credit_word(match: str) -> str:
    """The word before `@ site`: kept when it describes the track, else dropped."""
    word = re.split(r'\s*@', match, maxsplit=1)[0]
    return word if _is_descriptive(word) else ''


def _drop_ticked_brackets(text: str, patterns: Sequence['re.Pattern[str]']) -> str:
    """
    A bracket holding a ticked word goes whole (`[GROUP Modified]`,
    `[GROUP/OTHER]`), unless what else it holds describes the track:
    `[SDH GROUP]` keeps `[SDH]`.
    """
    for left, right in _BRACKETS:
        bracket = re.compile(rf'{re.escape(left)}([^{re.escape(left + right)}]*){re.escape(right)}')

        def one(match: 're.Match[str]') -> str:
            inner = match.group(1)
            if not any(p.search(inner) for p in patterns):
                return match.group(0)
            rest = inner
            for p in patterns:
                rest = p.sub(' ', rest)
            rest = _tidy(rest)
            return f'{left}{rest}{right}' if rest and _is_descriptive(rest) else ' '

        text = bracket.sub(one, text)
    return text


def replace(name: Optional[str], rules: Sequence[Dict[str, Any]]) -> Optional[str]:
    """The operator's own find-and-replace rules, in order; plain text unless marked regex."""
    if not rules:
        return name
    text = name or ''
    for rule in rules:
        find = rule.get('find') or ''
        if not find:
            continue
        repl = rule.get('replace') or ''
        if rule.get('regex'):
            text = re.sub(find, repl, text, flags=re.I)
        else:
            text = re.sub(re.escape(find), lambda _m: repl, text, flags=re.I)
    text = _tidy(text) if text != (name or '') else text
    return text or None


def check_rules(rules: Sequence[Dict[str, Any]]) -> Optional[str]:
    """Why a set of find-and-replace rules cannot be used, or None."""
    for number, rule in enumerate(rules, 1):
        find = rule.get('find') or ''
        if len(find) > 200 or len(rule.get('replace') or '') > 200:
            return f'Rule {number} is too long.'
        if rule.get('regex') and find:
            try:
                re.compile(find)
            except re.error as error:
                return f'Rule {number} is not a valid pattern: {error}.'
    return None


# ------------------------------------------------------------------ suggestions

#: Words that say something about a track: never suggested as junk.
_KEEP_WORDS = frozenset(w.lower() for w in (
    'sdh cc hi forced full dialogue dialog signs songs sign song lyrics karaoke honorifics '
    'commentary descriptive description described audio original dub dubbed dubtitle '
    'dubtitles stripped subs subtitles subtitle subtitle(s) caption captions closed text '
    'srt ass ssa pgs sup vobsub webvtt vtt flac aac ac3 ac-3 eac3 e-ac3 e-ac-3 dd dd+ ddp '
    'dts dts-hd hd ma truehd atmos opus pcm lpcm mp3 mono stereo surround kbps kb/s khz '
    'bit bits 10bit 8bit hevc avc x264 x265 h264 h265 h.264 h.265 av1 vp9 sdr hdr hdr10 dv '
    'dolby vision digital plus master audio main track default english usa us uk bd web '
    'webdl web-dl bluray blu-ray dvd tv the and of with by director directors cast crew '
    'latin american american european brazilian canadian castilian traditional simplified '
    'hong kong cantonese mandarin chinese india indian saudi arabia version cut extended '
    'theatrical alternate alt only part parts foreign non track sub dialogue bdrip webrip '
    'remux brazil latin america latino latam mexico china taiwan spain iberian portugal '
    'france french parisian canada quebec québec français francais vietnam british '
    'metropolitan austria swiss switzerland germany belgium flemish egypt uae japan korea '
    'australia europe macrolanguage full-subs united states kingdom ukraine sweden czechia '
    'poland russia turkey greece netherlands denmark finland norway hungary romania india '
    'israel thailand indonesia malaysia philippines singapore arab'
).split())
#: Language names as the languages write them, which releases use as names too.
_KEEP_WORDS |= {w.lower() for w in (
    'Español Castellano Latinoamérica Deutsch Français Italiano Português Brasil Русский '
    '中文 中文（简体） 中文（繁體） 简体 繁體 繁体 日本語 한국어 Polski Nederlands Svenska Dansk Suomi '
    'Norsk Bokmål Magyar Čeština Slovenčina Ελληνικά Türkçe Tiếng Việt Bahasa Indonesia '
    'Melayu हिन्दी தமிழ் తెలుగు ಕನ್ನಡ മലയാളം বাংলা ไทย العربية עברית Українська Română '
    'Hrvatski Srpski Српски Български Català Euskara Galego Íslenska Eesti Latviešu '
    'Lietuvių فارسی اردو Filipino'
).split()}
for _name in set(LANGUAGE_NAMES.values()):
    _KEEP_WORDS |= {w.lower() for w in _name.split()}
_KEEP_WORDS |= set(LANGUAGE_NAMES)


def _segments(name: str) -> List[str]:
    """The pieces of a name: each bracket's content, then the rest split at separators."""
    pieces: List[str] = []
    rest = name
    for left, right in _BRACKETS:
        for inner in re.findall(rf'{re.escape(left)}([^{re.escape(right)}]*){re.escape(right)}',
                                rest):
            pieces.append(inner)
        rest = re.sub(rf'{re.escape(left)}[^{re.escape(right)}]*{re.escape(right)}', ' | ',
                      rest)
    pieces += re.split(r'\s+[|~/\\-]\s+|\s*\|\s*|\s+~\s*', rest)
    out = []
    for piece in pieces:
        # `GROUP \ OTHER` inside one bracket: each name on its own.
        out += [p.strip(_SEPARATORS + ' ') for p in re.split(r'\s*[\\/,&]\s*', piece)]
    return [p for p in out if p]


#: A piece naming one of these is about the track, whatever else it says
#: (`Commentary by the director and cast`).
_STRONG = re.compile(r'(?<![a-z])(?:commentary|sdh|forced|signs?|songs?|descriptive|'
                     r'description|dialogue|honorifics|channels?)(?![a-z])', re.I)


def _is_descriptive(segment: str) -> bool:
    if not re.search(r'[^\W\d_]', segment):
        return True     # no letters at all: numbers, quotes, punctuation
    if _STRONG.search(segment):
        return True
    tokens = [t for t in re.split(r'[\s()._+@#"\']+', segment.lower()) if t]
    for token in tokens:
        if token in _KEEP_WORDS:
            continue
        if re.fullmatch(r'[\d.,:%x+/-]+(?:k|kbps|khz|ch|bit|p|fps|mb/s|kb/s)?', token):
            continue
        if re.fullmatch(r'(?:aac|ac-?3|e-?ac-?3|dts|flac|opus|ddp?\+?|truehd|pcm|mp3)'
                        r'[\d.,:%x+/-]*(?:k|kbps|ch)?', token):
            continue
        return False
    return True


def junk_candidates(name: Optional[str]) -> Set[str]:
    """Pieces of a name that describe nothing about the track: likely a group or a credit."""
    return {word for word, _ in _candidates(name)}


def credits_in(name: Optional[str]) -> Set[str]:
    """
    The candidates a release marks as credits: in brackets (`[GROUP]`,
    `(GROUP)`) or after an at sign (`Signs@GROUP`). A subtitle often credits
    the group whose subtitles it is, which is not the file's own group.
    """
    return {word for word, credit in _candidates(name) if credit}


def _candidates(name: Optional[str]) -> Set[Tuple[str, bool]]:
    if not name:
        return set()
    found: Dict[str, bool] = {}
    stripped = _CREDIT.sub(' ', _URL.sub(' ', _AT_SITE.sub(' ', name)))
    for credit in re.findall(r'@\s*(?!\d)([^\s|\[\](){}]+)', stripped):
        credit = credit.strip(_SEPARATORS)
        if credit and not _is_descriptive(credit):
            found[credit] = True
    stripped = _AT_CREDIT.sub(' ', stripped)
    bracketed = set()
    for left, right in _BRACKETS:
        for inner in re.findall(rf'{re.escape(left)}([^{re.escape(left + right)}]*){re.escape(right)}',
                                stripped):
            bracketed |= {p.strip(_SEPARATORS + ' ') for p in re.split(r'\s*[\\/,&]\s*', inner)}
    for segment in _segments(stripped):
        if len(segment) > 40 or _is_descriptive(segment):
            continue
        found[segment] = found.get(segment, False) or segment in bracketed
    return {(word, credit) for word, credit in found.items() if word and len(word) >= 2}


#: Words only a release name carries: quality, source and codec.
_RELEASE_WORDS = re.compile(
    r'(?<![a-z0-9])(?:(?:480|576|720|1080|1440|2160)[pi]|web[\s._-]?(?:dl|rip)|blu[\s._-]?ray|'
    r'b[dr][\s._-]?rip|bd[\s._-]?remux|remux|hdtv|dvd[\s._-]?rip|hd[\s._-]?rip|x26[45]|'
    r'h[\s.]?26[45]|hevc|xvid|10[\s-]?bit|e?ac-?3|ddp?[257]\.[01]|dts(?:-?hd)?|truehd)(?![a-z0-9])',
    re.I)
_VIDEO_SUFFIX = re.compile(r'\.(?:mkv|mk3d|mp4|m4v|avi|mov|wmv|ts|m2ts|webm)\s*$', re.I)


def release_title(title: Optional[str], words: Iterable[str] = ()) -> bool:
    """
    Whether the title stored inside a file is a release name or a credit,
    rather than what the film or episode is called.

    `Example.Show.S01E01.1080p.WEB-DL-GROUP`, `Example Show [GROUP]`,
    `Encoded by X`, `example.tv` and anything holding a ticked word are; so is
    a file name. `Example Film`, `E.T.` and `Episode Name` are not: nothing in
    them says release, and when in doubt the title is left alone.
    """
    text = (title or '').strip()
    if not text:
        return False
    if (_RELEASE_WORDS.search(text) or _VIDEO_SUFFIX.search(text) or _URL.search(text)
            or _CREDIT.search(text) or _LEADING_BY.match(text)):
        return True
    if '[' in text or '【' in text:
        return True
    if any(re.search(_word_pattern(word), text, re.I) for word in words if word):
        return True
    # A.B.C or A_B_C with no spaces is a scene name; E.T. and S.W.A.T. are not.
    if not re.search(r'\s', text):
        parts = [part for part in re.split(r'[._]', text) if part]
        if len(parts) >= 3 and sum(1 for part in parts if len(part) >= 2) >= 2:
            return True
    return False


def release_group(file_name: str) -> List[str]:
    """
    The release group a file name carries, with each shorter form, longest first.

    The last bracket at the end (`… [Bluray-1080p][GROUP].mkv`, or a suffix
    the operator's naming adds: `[GROUP-Tag]`) or a scene suffix
    (`….x265-GROUP.mkv`). For `[A-B-C]` this gives `A-B-C`, `A-B` and `A`,
    because which part is the group is not knowable from the name alone; a
    form only counts when a track name actually contains it.
    """
    stem = re.sub(r'\.[a-z0-9]{2,4}$', '', file_name, flags=re.I).strip()
    match = re.search(r'\[([^\[\]]+)\]\s*$', stem)
    if match:
        whole = match.group(1).strip()
    else:
        match = re.search(r'-([A-Za-z0-9][\w.]{1,30})$', stem)
        if not match:
            return []
        whole = match.group(1)
    forms = [whole]
    parts = whole.split('-')
    for cut in range(len(parts) - 1, 0, -1):
        forms.append('-'.join(parts[:cut]).strip())
    return [f for f in forms if len(f) >= 2]


def suggest_words(files: Sequence[Dict[str, Any]], saved: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """
    Words worth stripping from the names across a set of files, most common first.

    Each `files` entry: `{'name': file name, 'title': …, 'tracks': [...]}`.
    A word is pre-ticked when it is the file's release group, one the
    operator ticked before (`saved`), or a credit the release marked as one
    (in brackets or after an at sign, describing nothing about the track).
    Only words that some track name in these files contains are offered.
    """
    saved_lower = {w.lower(): w for w in saved if w}
    counts: Dict[str, Dict[str, Any]] = {}

    def add(word: str, file_index: int, ticked: bool, source: str):
        key = word.lower()
        entry = counts.setdefault(key, {'word': word, 'files': set(), 'ticked': False,
                                        'source': source})
        entry['files'].add(file_index)
        if ticked:
            entry['ticked'] = True
            entry['source'] = source

    for index, info in enumerate(files):
        # Video names are cleared by default and are almost all credits; the
        # file's own title is not a track. Suggest from what gets cleaned.
        names = [t.get('name') for t in info.get('tracks') or []
                 if t.get('type') in ('audio', 'subtitles') and t.get('name')]
        groups = [g.lower() for g in release_group(info.get('name') or '')]
        for name in names:
            for candidate, credit in _candidates(name):
                low = candidate.lower()
                if low in saved_lower:
                    add(saved_lower[low], index, True, 'saved')
                elif low in groups:
                    add(candidate, index, True, 'release group')
                elif credit:
                    add(candidate, index, True, 'credit')
                else:
                    add(candidate, index, False, 'track names')
            # Saved words that sit inside a longer piece still count.
            for low, word in saved_lower.items():
                if re.search(_word_pattern(word), name, re.I):
                    add(word, index, True, 'saved')
    out = [{'word': e['word'], 'files': len(e['files']), 'ticked': e['ticked'],
            'source': e['source']} for e in counts.values()]
    out.sort(key=lambda e: (not e['ticked'], -e['files'], e['word'].lower()))
    return out
