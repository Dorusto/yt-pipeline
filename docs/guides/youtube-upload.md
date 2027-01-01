# Upload to YouTube as private

`youtube_upload.py` sends a publish kit to your channel as a **private** video. It never notifies subscribers. It publishes only when you give a time with `--publish-at` (see [Schedule an upload](#schedule-an-upload)); otherwise you publish in Studio. The upload is done by [youtubeuploader](https://github.com/porjo/youtubeuploader) (Apache-2.0), which you install yourself. This guide was written for v1.26.0.

## Limits

1. **Private lock.** Since 2 November 2026, videos uploaded from unverified API projects are no longer locked as private ([revision history](https://developers.google.com/youtube/v3/revision_history)): "This change reverses the policy announced on July 28, 2020". The YouTube Help page [Videos locked as private](https://support.google.com/youtube/answer/7300965) may still describe the old lock. Check on your first test clip that Studio lets you change the visibility.
2. **Login lasts 7 days** while the consent screen is in "Testing". Google: a project "with an OAuth consent screen configured for an external user type and a publishing status of "Testing" is issued a refresh token expiring in 7 days" ([OAuth 2.0](https://developers.google.com/identity/protocols/oauth2)). Log in again with `--login`, or move the app to "In production" (see [Testing or In production](#testing-or-in-production)).
3. **One subtitle per upload.** youtubeuploader takes one caption file, and every run makes a new video. Add the other subtitle in Studio; the tool names the file.
4. **Daily quota** ([quota costs](https://developers.google.com/youtube/v3/determine_quota_cost)): 100 uploads a day in their own bucket, and 10,000 units a day for everything else, of which a subtitle costs 400 and a thumbnail 50.

## Set up Google (once)

Check before each step that your new project is the one selected in the top bar.

1. **Project.** Open <https://console.cloud.google.com/projectcreate>, signed in with the account that manages your channel. Enter a name and press **Create**.
2. **API.** Open <https://console.cloud.google.com/apis/library/youtube.googleapis.com>, check that the page says **YouTube Data API v3**, and press **Enable**.
3. **Consent screen**, now called "Google Auth Platform". Open <https://console.cloud.google.com/auth/branding> and press **Get started**. Enter the app name and your email, choose **External** under "Audience", enter a contact email, accept the policy and press **Create**.
4. **Test user.** Open <https://console.cloud.google.com/auth/audience>. Under "Test users" press **Add users** and add your own Google account.
5. **Client.** Open <https://console.cloud.google.com/auth/clients> and press **Create client**. Choose **Web application** and add this address under "Authorized redirect URIs": `http://localhost:8080/oauth2callback`. Press **Create**.
6. **Download the JSON before you close that window.** Google shows the full client secret only once, when it is created ([Manage OAuth Clients](https://support.google.com/cloud/answer/15549257)). If you lose it, add a new secret on the client's page.
7. **Store it** outside this repository and outside your video folders, for example `~/.config/yt-pipeline/youtube/client_secrets.json`, and run `chmod 700` on the folder and `chmod 600` on the file.

### Testing or In production

Google ties the 7-day login to "Testing". To avoid it, press **Publish app** on the [Audience page](https://console.cloud.google.com/auth/audience), if possible before the first login; if you logged in earlier, log in again afterwards. If the button cannot be pressed, fill in the "App domain" links on the [Branding page](https://console.cloud.google.com/auth/branding) first (home page, privacy policy, terms of service) and save. Leave the logo empty: with a logo, Google asks you to submit the app for verification. **Back to testing** on the Audience page undoes the change.

This changes who may log in to your Google app. It does not publish any video: uploads stay private.

An app with fewer than 100 users can be used without Google's verification ([when verification is not needed](https://support.google.com/cloud/answer/13464323)), but the login may show an "unverified app" warning. Keep the client file private either way.

The login gives youtubeuploader the right to manage your YouTube account, not only to upload. Keep the token file as private as a password. You can remove the access at <https://myaccount.google.com/permissions>.

## Install the program

Download the archive for your system from the [releases page](https://github.com/porjo/youtubeuploader/releases) together with `youtubeuploader_1.26.0_checksums.txt`. Check the archive before unpacking it; the line for your file must say `OK`:

```bash
sha256sum --ignore-missing -c youtubeuploader_1.26.0_checksums.txt
```

Then put `youtubeuploader` somewhere on your `PATH` and check it with `youtubeuploader -version`.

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
4. Upload and log in: `yt youtube_upload --kit <video folder>/kit --login`. The program cannot log in without uploading. A browser opens; choose the account, then the channel. Google may warn that the app is not verified; it is your own app, so continue.
5. In Studio check: the video is on the right channel and **Private**; you can change the visibility; title, description and the other language's title and description; tags; thumbnail; the uploaded subtitle. Then add the other subtitle, check the category, check "Made for kids" and "Altered content" (sent as "no"), and paste the pinned comment.
6. Delete the test video.

To add the video to a playlist you already have, pass its link or ID: `--playlist "https://www.youtube.com/playlist?list=..."` (repeatable). A title is refused, because youtubeuploader would create a new playlist when no title matches. The thumbnail goes up when the kit holds `thumbnail.jpg`; without it the tool warns. `--category 28` sets the category (27 Education, 28 Science & Technology).

**Check the subtitle while the video plays, not in Studio.** Studio can show the uploaded subtitle with empty lines, or not at all, although it works ([youtubeuploader #146](https://github.com/porjo/youtubeuploader/issues/146); seen again on 2026-12-24). Open the video, press the gear, then "Subtitles/CC", and pick the language without "auto-generated".

End screens, cards and the pinned comment are added in Studio; this tool does not send them. Links to other videos go in the description in `studio.md`.

Later runs need no `--login` until the login expires. The tool stops and says so instead of opening a browser.

## Schedule an upload

Add `--publish-at` with the time and its offset. The video goes up as private and YouTube makes it public at that time:

```bash
yt youtube_upload --video short.mp4 --title "One minute of rain" --description "No talking, only rain." --publish-at 2027-01-11T18:00:00+01:00 --dry-run
```

`--ai` sets "Altered content" to yes. Without it, check "Altered content" in Studio before that time, and check "Made for kids" either way.

## A Short without speech

A video without words has no subtitle, so it needs no kit:

```bash
yt youtube_upload --video short.mp4 --title "One minute of rain" --description "No talking, only rain." --dry-run
```

Read the title and the description, then run it again without `--dry-run`. It goes up as private like every upload, with no subtitle, thumbnail or tags; add those in Studio if you want them. `--playlist` and `--category` work as above. The record is `short.mp4.youtube_upload.json` next to the video, so each video in a folder has its own. The login files must be outside that folder.

## After an upload

`youtube_upload.json` in the kit records the video id, what was sent and what was not. While it is there the tool refuses to upload that kit again; `--again` makes a second video. If a run fails after the video is up (thumbnail or subtitle refused), the message says so: add the missing part in Studio instead of running again.

The kit's `studio.md` is what goes up, so you can edit it before uploading. A title you write by hand in the second language goes between two lines of three backticks under its heading.
