"""Independent evidence check of an existing station's genre and content labels."""
import json

from . import staged
from .intake import Row


PROMPT = '''Audit the supplied labels against the original excerpts only. The labels are
proposals, not evidence. Judge EACH genre independently, exactly once, without adding labels.
Give a brief English reason pointing to specific excerpt wording and number, or explain the gap.
- supported: recurring music explicitly described or clearly entailed. Accept translations,
  synonyms and broad genres covering the stated styles even without a literal label match.
- unsupported: no basis or contradicted. Never infer from geography, language, era, audience,
  mood, station format stereotypes, one show, artist or guest. A broad style does not prove a
  narrower one. For example, hits need not be pop, and dance music need not be house.
- redundant: fully covered by another supported label. Keep the most specific supported genre
  for the same music. Keep a broad genre if it also covers distinct programming or the narrower
  label is speculative. Do not drop both as redundant.
- uncertain: ambiguous or conflicting evidence for this feed.
Return the current content_type unchanged unless explicit evidence clearly warrants a change.
Music includes presenters, music interviews and live performances. Mixed requires substantial
recurring nonmusic programming alongside music, not occasional announcements. Silence about
speech does not disprove mixed. Explain the choice in content_reason, citing specific excerpt
wording for any change.'''

OUTCOMES = ('supported', 'unsupported', 'redundant', 'uncertain')


def request(station: Row, run: Row) -> Row:
    data = {'feed': run['name'], 'genres': station['genres'], 'content_type': station['content_type'],
            'excerpts': {str(i): source['text'] for i, source in enumerate(run['sources'])}}
    genre = {'type': 'string', 'enum': list(station['genres'])} if station['genres'] else staged.STRING
    decision = staged.schema(genre=genre, outcome={'type': 'string', 'enum': list(OUTCOMES)},
                             reason=staged.STRING)
    output_schema = staged.schema(decisions={'type': 'array', 'items': decision},
                                  content_type={'type': 'string', 'enum': ['music', 'mixed']},
                                  content_reason=staged.STRING)
    return {'model': staged.MODEL, 'temperature': 0, 'max_tokens': 2048, 'reasoning': {'enabled': False},
            'messages': [{'role': 'system', 'content': staged.RULES + '\n' + PROMPT},
                         {'role': 'user', 'content': json.dumps(data, ensure_ascii=False)}],
            'response_format': {'type': 'json_schema', 'json_schema': {
                'name': 'genre_check', 'strict': True, 'schema': output_schema}}}


def assess(station: Row, output: object) -> Row:
    """Keep only supported labels, requiring a complete one-to-one audit in any order."""
    genres = station['genres']
    invalid = {'valid': False, 'genres': [], 'decisions': [], 'content_type': station['content_type'],
               'content_reason': 'Invalid or incomplete assessment; retained original content type.'}
    if (not isinstance(output, dict) or output.keys() != {'decisions', 'content_type', 'content_reason'}
            or output['content_type'] not in ('music', 'mixed') or not staged.nonempty(output['content_reason'])
            or not isinstance(output['decisions'], list) or len(output['decisions']) != len(genres)):
        return invalid

    by_genre = {}
    for item in output['decisions']:
        if (not isinstance(item, dict) or item.keys() != {'genre', 'outcome', 'reason'}
                or item['genre'] not in genres or item['genre'] in by_genre
                or item['outcome'] not in OUTCOMES or not staged.nonempty(item['reason'])):
            return invalid
        by_genre[item['genre']] = item

    return {**output, 'valid': True, 'decisions': [by_genre[g] for g in genres],
            'genres': [g for g in genres if by_genre[g]['outcome'] == 'supported']}
