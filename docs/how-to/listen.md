# Listen

Press **Listen** on an answer, a draft, a prepared item, a scheduled result or a GTM
company page to hear it. The sentence being spoken is marked, its source numbers light
up, and the player names the page it is reading from. The voice is AI-generated, and the
player says so.

Code, wide tables and formulas are not read out; the voice says that one is there. Source
numbers are never read. You can pause, step a sentence, and change the speed (0.75× to 2×)
and the voice. **Read new answers to me** is off until you tick it.

## Switch it on

Listen has no button until a speech service is set up. pheasant never falls back to the
browser's own voice.

**ElevenLabs.** Set `ELEVENLABS_API_KEY` in `.env`. The default model is
`eleven_v4_turbo`, at $40 per million characters: about 4 cents a minute. Before you do:

- Text you listen to is sent to ElevenLabs. Turn off training on your data in your
  ElevenLabs account first.
- ElevenLabs keeps what it is sent, unless your plan is Enterprise. On Enterprise, set
  `assistant.speech.zero_retention: true`.
- For another region, set `assistant.speech.base_url`, for example
  `https://api.eu.residency.elevenlabs.io`.

**A server of your own.** Any server with an OpenAI-style `/v1/audio/speech` works:

```yaml
assistant:
  speech:
    provider: openai_compatible
    base_url: http://speech.internal:8880/v1
    model: kokoro
    voice: af_heart
    price_per_million_characters: 0
```

A provider with no known price must state one. With no price, nothing is spoken while
spending limits apply.

In a [listed](../security.md) install, no text goes to a speech server that is not on
`security.outbound.allow`. Listen then says why it is off. `pheasant egress` lists the
address.

## What it costs

| Limit | Default |
|---|---|
| New speech per person per day (`agents.speech_minutes_per_day`) | 30 minutes, counted as 1,000 characters a minute |
| The knowledge base's monthly spending limit | Speech counts toward it, under `speech_cost` in Usage |
| One item (`assistant.speech.max_characters`) | 20,000 characters; the player says when only the first part is read |

The same sentence in the same voice is made and paid for once, also when two people press
Listen at the same moment. It is kept for 7 days (`keep_days`) in PostgreSQL, separately
for each knowledge base. Playing it again costs nothing and does not count toward your
minutes. If you leave while a sentence is being made, it is still kept.

## From an agent or a script

| Surface | Use |
|---|---|
| `POST /speech` | Streams MP3. Send `text`, or `kind` (`artifact`, `prepared`, `scheduled`) and `id`. `part` reads one sentence |
| `POST /speech/script` | The sentences, sources and cost in characters. Free |
| `GET /speech`, `GET /speech/voices` | Whether it is on and your minutes left; the voices |
| `POST /speech/links`, MCP `read_aloud` | A link that plays once and ends in 5 minutes (`link_minutes`). It never holds the key |
| MCP `list_voices` | The voices |

An item is read only to someone who can open it. A link checks this again when it is
played. The id of a scheduled result is `<task>/<run>`.
