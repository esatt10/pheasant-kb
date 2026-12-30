# Read pages, pictures and video

pheasant can read the parts of a file that have no text layer: a scanned page,
a chart, a photo, what is said in a recording and what is on the screen while
it is said. Each result opens at its place: the page with the passage boxed,
the picture, or the recording at that second.

Everything here is **off until you turn it on**. With it off, a sync does what
it did before.

## Turn it on

1. Start the media worker. It is a separate container with no internet access
   that opens one file at a time (one core, 512 MB):

   ```bash
   docker compose -f compose.yaml -f deploy/compose/docker-compose.media.yml up -d
   ```

2. Name the services that listen and look, under `ingestion.media` in
   `pheasant.yaml`:

   ```yaml
   ingestion:
     captioner:
       provider: openai-spec        # reads pages, pictures and stills
     media:
       speech:
         provider: mai              # MAI-Transcribe on Azure Speech
         base_url: https://<your-resource>.services.ai.azure.com
         api_key_env: AZURE_FOUNDRY_API_KEY
       pictures:
         provider: voyage           # finds a page or still by how it looks
         api_key_env: VOYAGE_API_KEY
   ```

3. In **Admin → Configuration → Pages, pictures and video**, choose what each
   knowledge base reads. The same settings are `GET`/`PUT /media/settings`, MCP
   `manage_media` and "turn on reading pages" in the chat.

| Setting | Choices | What it does |
|---|---|---|
| Pages | Off, Auto, Every page | Draws each PDF page, TIFF page and slide picture. Auto asks the vision model only about pages with little text; Every page asks about all of them. |
| Recordings | Off, Words only, Words and picture | Words with times and speaker numbers, and what the picture shows. |
| Online video | Allowed files, And Google reads YouTube | Whether Google may be asked about a public YouTube video. |
| Videos in webpages | List then ask, Read allowed files | What happens to videos a page contains. |
| Sponsor segments | Keep, Mark only, Skip in answers | What happens to paid promotion in online videos and podcasts. |
| Ask above | dollars | A read that would cost more waits for an Admin's yes. |

With no key for a service pheasant works as before, and the source says what
it could not read.

## What can be read

| Kind | Formats |
|---|---|
| Pages | PDF, multi-page TIFF, pictures inside PowerPoint (a full slide view needs a PDF copy with the same name beside it) |
| Pictures | PNG, JPG, WebP, GIF, HEIC, TIFF, AVIF, BMP. SVG is left out. |
| Video | MP4, MOV, M4V, MKV, WebM, AVI, WMV, FLV, MPG, TS, 3GP, OGV, MXF |
| Sound | MP3, M4A, WAV, FLAC, OGG, AAC, Opus |

A `.ts` file is told from TypeScript by its first bytes.

**What you wrote wins and costs nothing**: `.extract.txt` for a page,
`.caption.txt` for a picture, and a caption track, `.vtt`, `.srt` or
`.transcript.txt` beside a recording.

A recording becomes moments. A moment ends where the picture changes and
someone pauses, is never longer than two minutes, and together they cover the
whole recording. What was said and what was shown are kept apart. Speaker
numbers are the speech service's guess: treat them as approximate. Nobody is
recognised by face or voice.

A damaged or encrypted file is named with its reason and the rest reads. A
file that has not changed is not read again, and a stopped read carries on from
the last finished moment.

## Add a video by its link

Paste a link in **Add**, or use `POST /media/links/check`, MCP
`check_media_link`, or "add this video" in the chat. Before anything is added
you see what would become searchable and what it costs.

| Link | What you get |
|---|---|
| A video or sound file on the web, or a podcast episode | A full record. The file is fetched once, read and deleted. |
| A recording in OneDrive, SharePoint or Google Drive | A full record, through the connection you already have. |
| Your own YouTube or Vimeo video | Its caption track, once you connect the account. |
| Somebody else's YouTube or Vimeo video | A link card: title, channel, length and description, your notes, and a player. |
| TikTok, Instagram, X and others | A link card. |

pheasant never downloads a YouTube video or takes its sound. YouTube details
are refreshed or deleted within 30 days.

Videos in the article of a web page are listed with their length and cost.
Nothing is read until you say yes. Advert frames, hidden players and silent
loops are not offered.

## Sponsor segments

In online videos and podcasts, paid promotion is marked with its start, end,
sponsor and how sure pheasant is. With **Skip in answers**, the sure ones are
left out of search, answers, wiki pages and drafts. Nothing is deleted: play
them, ask about the sponsor, or press **Not an ad** to put one back for good.
Your own recordings are left alone unless you mark their source.

A caller can ask for them with `include_sponsors: true` on `/search`,
`/assistant/chat`, `search_context` and `ask_knowledge_base`, or in an A2A
message's metadata.

## From the API and agents

| To do | HTTP | MCP |
|---|---|---|
| Read a page or a time range | `GET /documents/content?page=` or `?start=&end=` | `read_document` with `page`, or `start` and `end` |
| Every moment of a recording | `GET /media/record` | `read_document` |
| A page or still as a picture | `GET /media/still` | `get_image` with `still` |
| Play from the middle | `GET /media/play` (Range), `POST /media/play-links` | |
| What waits, and its cost | `GET /media/status` | `manage_media` |
| Say yes to a cost (Admin) | `POST /media/approve` | `manage_media` with `approve` |
| Mark or put back a sponsor part | `POST /media/sponsors` | `manage_media` |

A search result or citation carries a `place`: its kind, page or time range,
boxes (in thousandths of the page), preview and play address. Every address is
checked against the reader's access to the document.

## Costs and licences

Speech is about $0.10 an hour on MAI-Transcribe (a preview service) and about
$0.32 on the ElevenLabs fallback, which is used only once an Admin adds a key.
Looking at stills costs more than listening on a video with many slides. The
estimate is shown first, and the amount spent is kept beside it.

The media worker holds FFmpeg (GPL) and libheif (LGPL). They are in their own
image and pheasant talks to it over a socket.
