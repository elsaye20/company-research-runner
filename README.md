# company-research-runner

Scheduled downloader for public company filings (starting with SEC EDGAR). Runs on GitHub Actions.

- **Code only.** No documents, data, databases or keys are ever stored in this repository.
- Credentials live only in encrypted GitHub Actions secrets.
- SEC fair-access: declared User-Agent, at most 8 requests per second (SEC's limit is 10).
- Other sites: robots.txt and site terms respected; no logins, CAPTCHAs or bot checks bypassed.

Layout: `runner/` (database schema, allow-list rules, expected-list builder, fetchers), `.github/workflows/` (schedules).
