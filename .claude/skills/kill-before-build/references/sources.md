# Data sources

## Used by the scripts

- Hacker News: free Algolia search API.
- Reddit, G2, Capterra, Upwork, Etsy, Fiverr: Apify actors `apify~reddit-scraper`, `automation-lab~g2-scraper`, `memo23~capterra-scraper`, `blackfalcondata~upwork-scraper`, `epicscrapers~etsy-scraper`, `memo23~fiverr-scraper`.
- Google results: SerpApi.

Reddit, Etsy, Fiverr and Upwork ran and parsed on 2026-12-05. **G2 and Capterra have not been run.** Actors, input fields and prices change: if a run is `unparsed` or errors, compare the saved file with the actor's current listing. Reddit search returns posts, not comments. G2 and Capterra need a product URL, so find incumbents first.

Scraping these sites can breach their terms. Check what applies to you before using the paid sources.

## Optional extras

Keyword volume and CPC are not fetched by the scripts. Take them from a tool you already use and record them as `verified: "operator"`; without them, those signals stay `null`.
