# Tacet collections

**We choose what a collection promises. The pipeline chooses the stations and their order.**

A listener can already ask for jazz or browse stations in Brazil. A collection should answer a question that’s harder to put into a filter: *Where can I hear musicians taking a familiar tradition somewhere new?* Or simply, *What should I put on while the house is still waking up?*

The aim is the pleasure of browsing a good independent record shop. A few well-chosen shelves, names that make you want to look closer, and something you wouldn’t have known to ask for.

## Listen to what the catalog tells us

Finish selecting stations before choosing the lineup. A station earns its place in Tacet on musical merit, whether or not it fits a collection. A gap on a shelf is never a reason to admit a station. An excellent station can belong to no collections at all.

Once the catalog is complete, look for depth as well as breadth. Which scenes have several genuinely different voices? Where do distant stations share a musical sensibility? Which traditions, languages or ways of making radio would someone miss by browsing the most common genres?

For example, a strong group of early music stations might justify a collection of its own. If they mostly carry the same repertoire, a smaller selection alongside stations exploring other historical traditions might be more revealing. If neither idea holds up, leave it out. **The lineup is open.** Neither the old collections nor the examples below have a guaranteed place.

## Four ways in

Think of the lineup as an editorial magazine. Vary the kinds of stories it tells, without reserving a fixed number of slots for each.

| Lens | Working title | What would earn a place? |
| --- | --- | --- |
| Musical discovery | **Deep Cuts** | A recurring commitment to overlooked recordings or repertoire, not simply a station few people know. |
| Mood and occasion | **Slow Mornings** | A reliably gentle musical character across the regular output. A single quiet breakfast show isn’t enough. |
| Place and culture | **Sounds of Brazil** | A distinctive relationship to Brazilian music, wherever the station broadcasts. A Brazilian address alone tells us little about the music. |
| The art of radio | **Freeform** | Presenters with the freedom to make unexpected musical connections. A long list of genre tags isn’t proof. |

Keep the names evocative enough to invite curiosity and clear enough to set expectations. Give each collection a one-sentence introduction that tells listeners what they’ll hear. Radio changes throughout the day; describe a dependable character, never promise what’s playing this minute.

Give all musical traditions, eras and languages equal consideration. A beautifully programmed uninterrupted stream can be as compelling as a presenter-led show. Judge each by the particular promise it fulfills.

## Choosing the first lineup

After the production run, use the accepted catalog and its existing evidence to propose a short list of concepts. For each, bring back:

- **Title and promise.** What will a listener find here that ordinary browsing won’t give them?
- **Evidence of depth.** How many distinct stations clearly fit? Show a few real examples and explain what each adds.
- **A boundary case.** Which plausible candidate falls short, and why?
- **A reason to keep it separate.** Where would it overlap another proposal? Would combining them make either promise clearer?

Choose the concepts together. The example stations help us evaluate an idea; they aren’t permanent picks. Approve a brief for each concept covering its promise, inclusion criteria, exclusions and sequencing intent. The pipeline may suggest new concepts later, but it doesn’t publish them on its own.

Start with **roughly 10–15 collections** if the material warrants it. Fewer is better than several versions of the same idea.

## How membership should work

1. **Find plausible candidates.** Use the accepted cards, genres, descriptions, provenance and programming evidence. Look beyond exact tags so a cross-genre station or a station broadcasting from abroad can still surface. No additional searches.
2. **Judge the fit.** Have the model apply the approved brief to the evidence for this particular feed. Keep a short internal reason and its supporting evidence. Don’t transfer a network’s reputation to every sibling, or mistake an incidental track for a programming commitment. If the evidence is thin, leave the station out of this collection without changing its catalog status.
3. **Choose a complementary set.** Start with the strongest fits. Prefer a station that adds another sound, perspective or programming approach over a near-duplicate. Keep distinct regional voices; alternate stream URLs are not extra stations. Seek variety without geographic quotas. Fame, artwork and featured status earn no preference. Technical quality can break a close tie between playable choices.
4. **Sequence for discovery.** Make the first station an unmistakable expression of the promise. Use the next few to show its range. For *Deep Cuts*, that might mean following a rare soul archive with a specialist in overlooked electronic records. These are starting points for listening, not tracks in a continuous mix.
5. **Refresh and validate.** Reuse judgments while the brief, evidence and evaluation rules remain unchanged. Reconsider affected candidates and preserve the order when there’s no meaningful improvement. Check the final playable set for duplicate, missing or unavailable IDs before export. Replace a lost member only with another qualifying station; otherwise shrink or withhold the collection.

As **starting guardrails**, aim for 8–16 stations, withhold a collection below 6 strong fits and stop at 24. Never pad. A station may belong to several collections if it earns each place independently. Check for repeated opening picks and nearly identical lineups across the whole set. Membership never implies featured status.

## Listening and release

Listen once the collections are assembled. Try the first few stations in each, jump between collections and compare a few near misses. Can you hear why these stations belong together? Does the third choice reveal something the first didn’t? If several picks feel wrong for the same reason, revise the brief or the selection rule and regenerate. Listening tests the editorial decisions; it isn’t a manual approval queue for every refresh.

**Implementation status:** This is the proposed direction. The [current release process](MIGRATION.md#stage-a-local-release-candidate) reads explicit ordered station IDs from `editorial/catalog.toml`. The next step after catalog analysis and concept selection is to replace hand-maintained membership with generated, validated lists. Keep the existing ordered `collections.json` output and keep the selection evidence internal. Featured picks and network identities remain separate editorial decisions.
