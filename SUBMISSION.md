# Social Scheduler marketplace submission

Use the draft values below after the repository and release documentation are available to review. The [openTILL Builder Guide](https://main.opentill.io/builderdocs) lists the required review materials.

| Field | Draft value |
|---|---|
| Chip name | Social Scheduler |
| Short description | Draft and schedule merchant promotions on X, Facebook, and Instagram in one dashboard. |
| Category | Integration |
| Repository URL | Link to the Social Scheduler folder at the reviewed commit. |
| Documentation URL | Link to the publicly readable README at the same commit. |
| Live demo URL | Leave blank unless a sample-data demo is hosted and verified. |
| Logo URL | Leave blank unless a logo is hosted and verified. |
| Pricing model | Free, proposed |
| Price | US$0, proposed. Social API and hosting charges may apply separately. |
| Keywords | social media, scheduling, marketing, promotions, X, Facebook, Instagram |

## Full description for the listing

Plan a promotion once, choose the channels, and schedule it to publish automatically. Merchants can keep drafts, cancel pending sends, and track the publishing result for each channel.

The preview supports text posts to X, text or photo posts to Facebook Pages, and photo posts to Instagram professional accounts. Live publishing requires a configured deployment, eligible social accounts, and app permissions granted by the relevant networks. Merchants provide a public image URL for photo posts. A demo mode lets reviewers try the scheduling workflow with simulated publishing.

For marketplace review coordination, use [openTILL Support](https://main.opentill.io/Support). Merchant support terms will be established before rollout.

## Proposed openTILL integration

For review, run the standalone application in demo mode. For merchant rollout, agree with the platform team on where an installed Chip opens from the merchant dashboard, how openTILL entitlements map to access, and how the scheduler deployment is provisioned. The preview runs one deployment and database per merchant. A shared deployment would require openTILL identity and tenant isolation to be implemented and verified before rollout.

The proposed integration uses a merchant identity and Chip entitlement to control access. Merchants supply promotions, schedules, and image links. The scheduler uses its own clock to publish approved schedules independently of checkout. The platform team and builder should agree on how to pause publishing on uninstall, disconnect or revoke social account access, and retain or delete data after uninstall.

## Before submission

1. Use the commit-pinned source and documentation links for the 0.1.0 preview. Verify they load for reviewers.
2. Sign in as a Builder, open [Submit a Chip](https://main.opentill.io/SubmitChip), and use the listing values above. Check the [Builder Dashboard](https://main.opentill.io/BuilderDashboard) for **Submitted** status.
