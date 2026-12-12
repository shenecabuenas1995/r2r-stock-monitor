# R2R Stock Monitor

Runs on GitHub every 10 minutes, so your laptop can be closed, asleep or off.
The 10-minute timing comes from a free timer at cron-job.org that tells GitHub to start a check;
GitHub's own hourly schedule is a backup (GitHub delays its own schedules when busy).
> **Status, 12 Dec 2026: only new-pair alerts are working.** Around 1 AM (PH) on 10 Dec, R2R started
> showing sizes and stock only to logged-in trade customers. Restock, size and quantity alerts are
> off until R2R makes stock public again or gives approved access (stock feed or API). New pairs are
> still spotted from R2R's public sitemap, without sizes or stock. From 10 to 12 Dec the monitor
> wrongly read hidden stock as 0 and reported "No changes"; it now recognises hidden stock and keeps
> the last real numbers (from 9 Dec).

When stock is public, each run checks every product on https://shop.r2rfulfilment.com/ and emails you when it sees:

- **NEW PAIR**: a product added to the site
- **RESTOCK**: a pair that was completely sold out is back in stock
- **SIZES BACK**: a sold-out size is available again
- **STOCK INCREASE**: the quantity of a size went up

Each email lists the product name, brand, the change, every available UK size with its
quantity, and a link. All changes from one run go into one email.

Project page (public): https://github.com/shenecabuenas1995/r2r-stock-monitor

## Everyday things

- **See past checks:** on the project page, open the **Actions** tab. Green ticks mean the check ran.
  A red cross means it failed, and GitHub emails you when that happens.
- **Run a check right now:** Actions → *R2R stock check* → **Run workflow**.
  Tick "Only send a test email" to just test the email.
- **Send alerts to the ads team too:** Settings → Secrets and variables → Actions → edit
  `RECIPIENTS` and list the addresses separated by commas,
  e.g. `you@example.com, ads@example.com`.
- **Pause it:** Actions → *R2R stock check* → "..." → **Disable workflow**. Enable it the same way.
  To pause only the 10-minute timer, switch off the job at https://console.cron-job.org.

## The 10-minute timer (cron-job.org)

Set up 2026-12-10. The cron-job.org job "R2R stock check" runs every 10 minutes and sends:

- **URL:** `https://api.github.com/repos/shenecabuenas1995/r2r-stock-monitor/actions/workflows/monitor.yml/dispatches`
- **Method:** POST, **body:** `{"ref":"main"}`
- **Headers:** `Content-Type: application/json`, `Accept: application/vnd.github+json`,
  `Authorization: Bearer <GitHub key>`

The GitHub key is a fine-grained access key named **cron-job r2r** (GitHub → Settings → Developer
settings → Fine-grained tokens). It can only start runs on this one project (Actions: read and
write) and never expires. It is stored only in cron-job.org, never in this project.

- **Is the timer working?** In cron-job.org, the job's **History** should show successful runs
  (GitHub answers `204`), and GitHub's Actions tab shows runs marked *workflow_dispatch*.
- **If it shows 401 Unauthorized:** GitHub didn't accept the key. Open the job → Edit →
  Advanced and check the Authorization value reads `Bearer github_pat_...` (one space, all on
  one line). On 2026-12-10 the first run failed with 401 because only `Bearer` had been saved
  and the key itself was never pasted. If the key was deleted or has expired, make a new one
  with the same settings and paste it in after `Bearer `.
- **If it shows 403:** the key is missing the Actions: Read and write permission for this project.
- **Timer verified 2026-12-10:** the 12:50 PM timer run started a GitHub check, and a test email
  arrived. (Stock was already hidden by then, so that check did not read real stock.)

## Security check (2026-12-10)

Before and after going public, the public project and every public run log were scanned. No
Gmail address, Google app password or GitHub key was found anywhere. Secret values show as `***`
in the logs, and commits use GitHub's no-reply address. Re-check after any change by searching
the code for your email and `github_pat_` before pushing.

## Notes

- This project is public, which gives it unlimited free GitHub minutes. Your email address and
  Google app password live only in GitHub Secrets: they are never in the code and are hidden in
  the logs.
- If you delete the Google app password used for this, emails stop. To use a new one, run this
  in Terminal and paste the new code:
  `gh secret set SMTP_PASSWORD -R shenecabuenas1995/r2r-stock-monitor`
- If R2R limits the checks (429), the monitor waits as long as R2R asks. You only get a "paused" email
  if it lasts more than an hour, and one more when checks get through again.
- "ASIC Gel-1130 White Storm Cloud" and "ASICS Gel-1130 White Storm Cloud" are two separate R2R
  listings with their own sizes and stock. They are tracked separately.
- If R2R's product list can't be read at all, the check fails and GitHub emails you.
- `install.sh` is the old laptop-only version. It's not needed now, and running it would make
  you get every alert twice.
