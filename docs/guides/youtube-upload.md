# Upload to YouTube as private

`youtube_upload.py` sends a publish kit to your channel as a **private** video. It never publishes, schedules or notifies subscribers; you do that in Studio. The upload is done by [youtubeuploader](https://github.com/porjo/youtubeuploader) (Apache-2.0), which you install yourself. This guide was written for v1.26.0.

## Limits

1. **Private lock.** Since 2 November 2026, videos uploaded from unverified API projects are no longer locked as private ([revision history](https://developers.google.com/youtube/v3/revision_history)): "This change reverses the policy announced on July 28, 2020". The YouTube Help page [Videos locked as private](https://support.google.com/youtube/answer/7300965) may still describe the old lock. Check on your first test clip that Studio lets you change the visibility.
2. **Login lasts 7 days** while the consent screen is in "Testing". Google: a project "with an OAuth consent screen configured for an external user type and a publishing status of "Testing" is issued a refresh token expiring in 7 days" ([OAuth 2.0](https://developers.google.com/identity/protocols/oauth2)). Log in again with `--login`.
3. **One subtitle per upload.** youtubeuploader takes one caption file, and every run makes a new video. Add the other subtitle in Studio; the tool names the file.
4. **Daily quota** ([quota costs](https://developers.google.com/youtube/v3/determine_quota_cost)): 100 uploads a day in their own bucket, and 10,000 units a day for everything else, of which a subtitle costs 400 and a thumbnail 50.

## Set up Google (once)

1. Open <https://console.cloud.google.com> and create a project.
2. Under "APIs & Services", "Library", enable **YouTube Data API v3**.
3. Set up the OAuth consent screen: user type **External**, leave it in **Testing**, and add your own Google account as a test user.
4. Under "Credentials", create an **OAuth client ID** of type **Web application** with the redirect URI `http://localhost:8080/oauth2callback`.
5. Download the JSON. Keep it outside this repository and outside your video folders, for example `~/.config/yt-pipeline/youtube/client_secrets.json`, and run `chmod 700` on the folder and `chmod 600` on the file.

The login gives youtubeuploader the right to manage your YouTube account, not only to upload. Keep the token file as private as a password. You can remove the access at <https://myaccount.google.com/permissions>.

## Install the program

Download the archive for your system from the [releases page](https://github.com/porjo/youtubeuploader/releases) and put `youtubeuploader` somewhere on your `PATH`.

## Tell the tool where the files are

In `config.yaml` (or with `--secrets`/`--token`, or `YT_PIPELINE_YOUTUBE_SECRETS`/`YT_PIPELINE_YOUTUBE_TOKEN`):

```yaml
youtube:
  client_secrets: ~/.config/yt-pipeline/youtube/client_secrets.json
  token: ~/.config/yt-pipeline/youtube/token.json
  # uploader: /path/to/youtubeuploader
```

The token file does not exist yet; the first login writes it.

If you used youtubeuploader before, move its old `request.token` and `client_secrets.json` out of its config folder (`~/.config/youtubeuploader/` on Linux): the program falls back to them when the file you named is missing.

## First test clip

1. Make a short test clip and build its kit (`publish_kit.py`, or `publish.py --kit`).
2. Dry run, which needs no program, no login and no network:
   `yt youtube_upload --kit <video folder>/kit --dry-run`
3. Read the title, the description, the files and the line naming the subtitle left to add by hand.
4. Upload and log in: `yt youtube_upload --kit <video folder>/kit --login`. The program cannot log in without uploading. A browser opens; choose the account, then the channel. Google warns that the app is not verified; continue as a test user.
5. In Studio check: the video is on the right channel and **Private**; you can change the visibility; title, description and the other language's title and description; tags; thumbnail; the uploaded subtitle. Then add the other subtitle, pick the category, check "Made for kids" and "Altered content" (sent as "no"), and paste the pinned comment.
6. Delete the test video.

To add the video to a playlist you already have, pass its link or ID: `--playlist "https://www.youtube.com/playlist?list=..."` (repeatable). A title is refused, because youtubeuploader would create a new playlist when no title matches. The thumbnail goes up when the kit holds `thumbnail.jpg`; without it the tool warns.

Later runs need no `--login` until the login expires. The tool stops and says so instead of opening a browser.

## After an upload

`youtube_upload.json` in the kit records the video id, what was sent and what was not. While it is there the tool refuses to upload that kit again; `--again` makes a second video. If a run fails after the video is up (thumbnail or subtitle refused), the message says so: add the missing part in Studio instead of running again.

The kit's `studio.md` is what goes up, so you can edit it before uploading. A title you write by hand in the second language goes between two lines of three backticks under its heading.
