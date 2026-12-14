# Tacet collections

**We choose what a collection promises. The pipeline chooses the stations and their order.**

Start with the listener’s next decision. What can I put on while I work? Where can I hear songs I grew up with? Who’s playing great new bands? A listener should be able to pick something in seconds, even if they don’t know a single station by name.

## The first edition

Lead with everyday listening, familiar sounds and a few easy ways to discover something new. This is an editorial judgment, not a ranking from audience data. The number of stations in a genre tells us what we can offer, not how many people want it.

[The ordered briefs](editorial/collections.toml) define the lineup. They’re interleaved so a listener who wants energy doesn’t have to scroll through half a dozen quiet collections first.

- **Music for a moment.** Slow Mornings can include a gentle singer. Deep Focus should leave room to think. Late Night Jazz needs both the music and the mood. Acoustic Coffeehouse puts the voice and the song up front.
- **Songs you know.** Feel-Good Hits promises upbeat, familiar music across eras. 80s & 90s Throwbacks promises a particular time. Classic Rock Road Trip makes room for guitar-led album tracks alongside the hits.
- **A way into a favorite sound.** Classical Essentials, Soul & Funk, Country Roads and Hip-Hop Essentials give listeners several starting points, from familiar records to different interpretations of the same tradition.
- **Music to move to.** Latin Dance Party and On the Dance Floor offer different rhythms and settings: social dance traditions and contemporary Latin hits on one side, electronic club sets on the other.
- **Something new to you.** Indie Discovery follows emerging bands and independent releases. Crate Diggers looks back through overlooked records. Around the World connects musical traditions, while Sounds of Brazil and Reggae & Dub each explore a musical world in depth.
- **After dark.** Night Drive needs a steady pulse as well as atmosphere. A quiet ambient feed might suit Deep Focus but won’t carry a drive home.
- **What makes radio special.** College Radio puts students in charge of the music. Independent Airwaves features community and independent programmers outside campus radio. Live from the Studio is about hearing musicians perform, not just a host broadcasting live.

These are briefs, not guaranteed placements. A collection sits out if fewer than six distinct stations make a strong case. The first edition doesn’t need a shelf for every specialist interest. Keep unusual stations in the catalog and let them surprise people within a broader collection when they genuinely fit. A station can also belong to no collection at all.

## Choosing future concepts

Give all musical traditions, eras and languages equal consideration. Familiar songs needn’t be English-language hits. A beautifully programmed uninterrupted stream can serve a listener just as well as a presenter-led show. Neither fame nor obscurity is a qualification.

Before adding a brief, answer four questions:

1. **Who would press play, and when?** Give it a clear name and one sentence describing a dependable sound, not a promise about what’s playing this minute.
2. **What does it offer beyond a filter?** Show several real stations and what each adds. Count distinct programs, not stream URLs or variations from one network.
3. **What falls short?** A jazz station with one mellow evening show can be excellent without being a fit for Late Night Jazz.
4. **Is it different enough?** Compare the actual picks and opening choices. Combine similar ideas rather than filling the page with near-identical lineups.

Choose concepts together. Examples help evaluate an idea; they aren’t permanent picks. The pipeline may suggest future concepts but doesn’t publish them on its own.

## Write the objective before the examples

Write `criteria` as a standalone answer to **what should a listener reliably get when they tune in?** State the qualities that must be present together and the boundary that would break the promise. Leave illustrative lists to the public description, retrieval pattern or sequencing notes. Read the title, description and criteria together: would an unexpected candidate that delivers on the promise get a fair hearing?

For Night Drive, the test is whether the electronic music creates both forward motion and atmosphere. A station needn’t say “night drive” or play a particular genre. A beatless stream misses the motion; a relentless peak-hour set misses the mood. For College Radio, students actually shaping the music is part of the promise, not an example. A station sounding adventurous doesn’t establish that.

## How membership works

1. **Find leads.** Each brief’s pattern searches accepted station names, descriptions, genres, facts and original quotations. No new searches. A keyword match never earns membership.
2. **Judge each feed.** The title and public description give listener context. The objective decides fit, and the named feed’s excerpts supply the evidence. The evaluator does not see retrieval patterns, sequencing notes, draft cards or genre guesses. Scores run from 0 (unrelated) to 4 (defining). A 3 or 4 also needs a matching quote from the specified excerpt. This verifies the text, not the interpretation. The private audit keeps the reason, quote, index and source URL.
3. **Sequence for discovery.** Open with a strongest fit, then vary programming families, musical distinctions and genres. Limit known bank or network siblings to two, space shared sites and avoid obvious alias pairs. Prior appearances break ties, then stable IDs. Never pad. This edition caps collections at 16.
4. **Refresh.** Reuse judgments while the title, description, objective, feed input and evaluation rules remain unchanged. Sequencing notes do not affect scores; changing a pattern may nominate new candidates. Playback failures trigger reselection from the surviving eligible pool, not weaker scores. Featured picks and network identities remain separate editorial decisions.

## Listening and release

[Run the curated edition](MIGRATION.md#automate-genre-checks-and-collections) to produce the preview, audit and listening playlist. Try the first few stations in each collection, jump between collections and compare near misses. Can you hear why the stations belong together? Does the third choice reveal something the first didn’t? If several picks feel wrong for the same reason, revise the brief or the selection rule and regenerate. Listening tests editorial decisions; it isn’t a manual approval queue for every refresh.

The release exports only ordered collection IDs, names, descriptions and station references. Keep the selection evidence private.
