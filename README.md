# R2R Stock Monitor

Runs on GitHub every 10 minutes, so your laptop can be closed, asleep or off.
The 10-minute timing comes from a free timer at cron-job.org that tells GitHub to start a check;
GitHub's own hourly schedule is a backup (GitHub delays its own schedules when busy).
Each run checks every product on https://shop.r2rfulfilment.com/ and emails you when it sees:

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
- **If it shows 401 or 403:** the key was deleted or expired. Make a new key with the same
  settings and paste it into the job's Authorization header after `Bearer `.

## Notes

- This project is public, which gives it unlimited free GitHub minutes. Your email address and
  Google app password live only in GitHub Secrets: they are never in the code and are hidden in
  the logs.
- If you delete the Google app password used for this, emails stop. To use a new one, run this
  in Terminal and paste the new code:
  `gh secret set SMTP_PASSWORD -R shenecabuenas1995/r2r-stock-monitor`
- If R2R redesigns its site, the check fails with `ERROR no products read` and GitHub emails you.
- `install.sh` is the old laptop-only version. It's not needed now, and running it would make
  you get every alert twice.
