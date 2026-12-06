# Get a post

A bot hands `unreel '<link>'` a link to a public post of Instagram or X: an image post, a carousel or a text post. unreel reads it logged out, with one paced page request on Instagram, saves each item's largest image, turns it into a frame with ffmpeg, reads it with the OCR, keeps it as a picture, and prints one JSON object with `state` `done`: `metadata.source_type` `image post`, `carousel` or `text post`, the post's text in `metadata.description`, no `duration`, an empty transcript with the gap `no audio track: a post with no video`, and per item a picture, with `item`. An item that is a video is heard and read as a video is: its sound and its video downloaded alone, its transcript lines, screen lines and pictures carrying its `item` and its own times.

## Sub-features

- `post-image` reads an image post.
- `post-carousel` reads a carousel: one picture per item, in the post's order.
- `post-carousel-video` hears and reads a carousel's video: its lines and slides with `item` and their times.
- `post-show` lists each picture with `item` and `file`, no `from` or `to`.
- `post-x-text` reads an X text post: its text, no picture.
- `post-x-long` keeps a long X post's full text, past the 280 characters X cuts at.
- A word printed on an item and its screen line with `item` are held by the tests, not by a step: no post here holds printed text.

## How to get to it (user POV)

- `unreel '<link>'`, then `unreel show '<id>'`.

## Driving it with verify.py

Preconditions:

- A run is open and no Instagram request has been made in it. The image post and the carousel take 2 of the run's 3 Instagram page requests, so this journey runs in a run of its own, before or after the run of [get-link](./get-link.md) and [get-failure](./get-failure.md). The helper refuses a third Instagram link in a run, so the Instagram carousel with a video runs in a run of its own, before any other journey. The X steps ask Instagram nothing.

- **Image post.** Run `verify.py unreel get-post image -- 'https://www.instagram.com/p/DcOX3hWFiey/' --wait 300`. Exit 0, `state` `done`, `metadata.extractor` `Instagram`, `metadata.channel` `nasa`, no `metadata.duration`. Run `verify.py check get-post <id> --state done --source-type 'image post' --pictures 1 --gap 'a post with no video'`. All `PASS`.
- **Carousel.** Run `verify.py unreel get-post carousel -- 'https://www.instagram.com/p/DUtJS9QEt0z/' --wait 300`. Exit 0, `state` `done`, `metadata.channel` `nasa`. Run `verify.py check get-post <id> --state done --source-type carousel --pictures 3 --gap 'a post with no video'`. All `PASS`.
- **X text post.** Run `verify.py unreel get-post x-text -- 'https://x.com/NWS_NTWC/status/2127267893574275172' --wait 120`. Exit 0, `state` `done`, `metadata.extractor` `twitter`. Run `verify.py check get-post <id> --state done --source-type 'text post' --description-has 'No tsunami observed' --gap 'a post with no video'`. All `PASS`.
- **X Article post.** Run `verify.py unreel get-post x-article -- 'https://x.com/Write/status/1765884209527394325' --wait 120`. Exit 0, `state` `done`. Run `verify.py check get-post <id> --state done --source-type 'image post' --pictures 1 --description-has 'Introducing Articles on X' --gap 'a post with no video' --gap 'the rest needs a login'`. All `PASS`.
- **X carousel.** Run `verify.py unreel get-post x-carousel -- 'https://x.com/NASA/status/2041557036274475228' --wait 300`. Exit 0, `state` `done`. Run `verify.py check get-post <id> --state done --source-type carousel --pictures 4 --gap 'a post with no video'`. All `PASS`. The record log's `frames` event names `largest_offered_px` 5568 for each photo.
- **Instagram carousel with a video.** Run `verify.py unreel get-post ig-carousel-video -- 'https://www.instagram.com/p/Dd7GZ70jYuM/' --wait 300`. Exit 0, `state` `done`, `metadata.channel` `louisvuitton`, `metadata.transcript.chunks` 1. Run `verify.py check get-post <id> --state done --source-type carousel --pictures 7 --screen-has 'la fabrique du temps' --gap 'no speech found'`. All `PASS`. Item 2, a watch dial turning, with sound and no words, keeps 4 slides, `item-2-<ms>.jpg`; items 1, 3 and 4 keep one picture each.
- **X carousel with a video.** Run `verify.py unreel get-post x-carousel-video -- 'https://x.com/NWS/status/2125280854251278457' --wait 300`. Exit 0, `state` `done`, `metadata.transcript.chunks` 1. Run `verify.py check get-post <id> --state done --source-type carousel --pictures 4 --screen-has thursday --gap 'no speech found'`. All `PASS`. Item 2, a forecast map with no words, keeps 3 slides; the map's corner reads `Thursday, November 26, 7am EST`.
- **X long post.** Run `verify.py unreel get-post x-long -- 'https://x.com/NASAAdmin/status/2106467844082770233' --wait 120`. Exit 0, `state` `done`. Run `verify.py check get-post <id> --state done --source-type video --description-has 'Starliner-1 demonstration mission'`. All `PASS`: the post holds a video too, and the words are past X's 280 characters, so only the post's full text holds them.
- **Show it.** Run `verify.py unreel get-post show -- show '<the carousel id>'`. `transcript` is `[]`. `pictures` lists `item` 1, 2 and 3 in order, with no `from` or `to`, each `<folder>/<file>` 720 px on its longer side, 720 by 480 for these photos. `screen_text` is `[]` and `metadata.screen.reason` is `no_text`: the photos hold no printed text.

## Gotchas

- Neither post holds printed text, so no step reads a word off an image. A post's lines are read by the same Vision step as a video's frames, and `item` lines are held by the tests. A public text post of an official account, found on a web page, would add that step.
- A picture under 720 px on its longer side means yt-dlp kept a small size of the image: a finding. The record log's `frames` event names `largest_offered_px` per item, 1080 for both Instagram posts.
- The image post and the first carousel are images only. Neither public carousel with a video has speech in its video, so no step here reads a video item's words: `item` on transcript lines, and `--item-says <item>:<words>`, are held by the tests until a public carousel of an official account with a spoken video is found on a web page. Show a carousel with a video and each of its video's screen lines has `item` and `start`, each slide `item`, `from` and `to`.
- A video item yt-dlp finds no format of keeps its cover as its picture, and the gap names it: `the videos of a carousel are not heard`.
- A video item fails the job as `fetch_error` with `HTTP Error 404` when yt-dlp downloads the formats it picked for its read instead of the one asked: the saved info must not keep an entry's `requested_formats`.
- A post that fails as `fetch_error` with `yt-dlp brought` in `error.detail` means an image did not download whole, or Instagram's image servers refused it logged out. Run it once more; a second one is a finding.
- A post that fails as `dead`, while the control reel loads, was deleted: pick another public post of an official account, from a web page, in a PR that changes this file.
- `blocked` ends the run: clean up, report it, and wait a day before the next Instagram journey.
- The record's source is `https://www.instagram.com/reel/<code>/` for a `/p/<code>/` link: unreel keeps one id per post, whatever its path.
