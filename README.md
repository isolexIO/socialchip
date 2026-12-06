# Social Scheduler

Draft and schedule promotions for X, Facebook Pages, and Instagram professional accounts from one dashboard.

## Version and compatibility

This is the 0.1.0 standalone preview for openTILL Chip review. It uses Python 3.12 and SQLite from the Python standard library. Chrome 158 was used to verify the dashboard. Use the commit pinned in the documentation link for the exact review version. See [the marketplace submission notes](SUBMISSION.md) for the proposed openTILL integration.

## Run the demo

From the project directory, start the application and open [Social Scheduler](http://127.0.0.1:8080).

```sh
python3 app.py
```

Demo mode simulates publishing with local data and requires no provider accounts, tokens, or network access.

1. Enter a sample promotion such as “Fresh pastries from 8 AM this Saturday.” Add a public HTTPS JPEG URL if selecting Instagram. Demo mode records the URL without contacting it.
2. Select your channels and choose **Save draft**. Choose **Edit draft** in Post history to reopen it.
3. Pick a future date and time and choose **Schedule post**. Keep the process running through the scheduled time and check for **Simulated** on each selected channel.
4. Schedule another post, choose **Cancel pending**, and confirm. Check that the dashboard shows it as **Canceled**.

## Configure live publishing

Use a persistent data directory with access restricted to the service account. Run one deployment per merchant, with one account per configured network. Use a separate database path for live use so demo posts and results stay in the demo database. Terminate HTTPS at a trusted reverse proxy and keep the application bound to loopback when the proxy is on the same host. Set the environment variables through the deployment’s secret manager or protected configuration. Restart the service when account credentials change.

| Environment variable | Purpose |
|---|---|
| `SCHEDULER_MODE` | `demo` is the default. Set to `live` to call configured social APIs. |
| `SCHEDULER_HOST` | Bind address. Defaults to `127.0.0.1`. Demo mode requires loopback. |
| `SCHEDULER_PORT` | Port. Defaults to `8080`. |
| `SCHEDULER_DB` | SQLite file path. Defaults to `data/scheduler.sqlite3`. Use a separate path such as `data/live.sqlite3` for live deployment. |
| `SCHEDULER_USER` | Dashboard username in live mode. Defaults to `merchant`. |
| `SCHEDULER_PASSWORD` | Dashboard password. Use a long, unique secret. Required in live mode. |
| `X_ACCESS_TOKEN` | OAuth 2.0 user-context token authorized to create X posts. |
| `META_GRAPH_VERSION` | Meta Graph API version for the configured Meta app. Use a version the app supports. |
| `FACEBOOK_PAGE_ID` | Target Facebook Page ID. |
| `FACEBOOK_PAGE_TOKEN` | Page access token authorized to publish on the target Page. |
| `INSTAGRAM_ACCOUNT_ID` | Instagram professional account ID from Instagram API with Facebook Login. |
| `INSTAGRAM_ACCESS_TOKEN` | Facebook Page access token authorized to publish to the configured linked Instagram account. |

| Channel | Supported posts | Prerequisites |
|---|---|---|
| X | Text | X developer app with write access and OAuth user authorization for the intended account. [X Create Post](https://docs.x.com/x-api/posts/create-post) |
| Facebook Pages | Text or one photo | Page access token for a user with the Page’s content creation task. Configure `pages_manage_posts`, `pages_read_engagement`, and `pages_show_list` as required by Meta. [Page Feed](https://developers.facebook.com/docs/graph-api/reference/page/feed/) · [Page Photos](https://developers.facebook.com/docs/graph-api/reference/page/photos/) |
| Instagram | One JPEG photo with caption | Professional account linked to the Facebook Page for Instagram API with Facebook Login. Configure `instagram_basic`, `instagram_content_publish`, and `pages_read_engagement`, plus any permissions Meta requires for the account’s setup. Meta must be able to fetch the public HTTPS JPEG URL when the job runs. [Instagram content publishing](https://developers.facebook.com/documentation/instagram-platform/content-publishing) |

Start the same entry point after provisioning the environment. Sign in through the HTTPS reverse proxy and confirm that the dashboard shows the channels you configured. Keep the scheduler process running to publish on time. Hosting and social API fees depend on the merchant’s accounts and provider plans.

## Data and permissions

Each deployment stores promotions, image URLs, schedules, per-channel delivery state, and returned provider identifiers in its own SQLite database. Restrict access to the database and backups to the operator. Supply social tokens through protected server environment variables. Set access scopes for the approved publishing flows and rotate tokens when necessary.

Live mode sends the selected channel its post content and any image URL used for publication. The provider may fetch the image URL directly. Keep each linked image available until publishing completes and use an asset that you can share publicly. The standalone preview requires no openTILL POS account or data.

To disable publishing, cancel any scheduled work you want to discard and stop the scheduler. Uncanceled jobs that become due while it is stopped will run when it restarts. To remove the deployment permanently, stop the process, revoke the social tokens, and remove the database and any copies or backups according to the merchant’s retention decision. Manage published posts on the social accounts.

## Testing and recovery

```sh
python3 -m unittest discover -v
```

All 16 tests passed on Python 3.12.3, covering scheduled delivery, concurrency, restart recovery, cancellation, and provider request and error handling with mocked HTTP responses. The local walkthrough passed in Chrome 158. It created a draft through the browser, scheduled it, confirmed simulated results for all three channels, and canceled a separate queued post. Live publishing through merchant-authorized accounts still requires verification.

Review individual delivery results when a channel fails. If you see **Verify result**, check the destination account. Choose **Record publication** and enter the post ID if the post is already there. If you verify that it is absent, choose **Retry** and confirm the result in the dialog.

The preview uses manually provisioned tokens. The operator is responsible for a running scheduler, token rotation, API access approval where required, and keeping any public images available. Work with the platform team to agree on a hosted openTILL integration before merchant rollout.

## Support and pricing

The draft listing is free. Hosting and provider API fees may apply. The review release includes [review permission](LICENSE). For marketplace review coordination, use [openTILL Support](https://main.opentill.io/Support). Merchant support terms need to be established before rollout.
