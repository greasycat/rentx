# Rentx
Explore Places to Rent

# Features
- Scrapping places
- Visualization and analysis
- Email automation
- Human interaction to bypass check

# Workflow
1. Search stage (collect as much as info we can)
2. Reivew stage (deeper collection, clean and process user review)
3. Report Synthesis + Visualization
4. Email inquiry automation


## Search Stage

### Sites to support
- Zillow.com (later Apartment.com)
- Google Map search

### Scaping methods 
- playwright
- scrapy (if it works)

## Pre-Filter (to save time)
- Price Range
- Amenities

Example
```
https://www.zillow.com/tucson-az/rentals/?searchQueryState={%22isMapVisible%22%3Atrue%2C%22mapBounds%22%3A{%22west%22%3A-111.23347430603846%2C%22east%22%3A-110.66287188904627%2C%22south%22%3A32.08249594111425%2C%22north%22%3A32.43872206279403}%2C%22regionSelection%22%3A[{%22regionId%22%3A7481%2C%22regionType%22%3A6}]%2C%22filterState%22%3A{%22fr%22%3A{%22value%22%3Atrue}%2C%22fsba%22%3A{%22value%22%3Afalse}%2C%22fsbo%22%3A{%22value%22%3Afalse}%2C%22nc%22%3A{%22value%22%3Afalse}%2C%22cmsn%22%3A{%22value%22%3Afalse}%2C%22auc%22%3A{%22value%22%3Afalse}%2C%22fore%22%3A{%22value%22%3Afalse}%2C%22mp%22%3A{%22max%22%3A1500}%2C%22ac%22%3A{%22value%22%3Atrue}%2C%22sort%22%3A{%22value%22%3A%22featured%22}%2C%22cat%22%3A{%22value%22%3Atrue}}%2C%22isListVisible%22%3Atrue%2C%22mapZoom%22%3A12%2C%22usersSearchTerm%22%3A%22Tucson%20AZ%22%2C%22pagination%22%3A{}}
```

### Info to collect
- Name
- Address and Coord (optional)
- Agents Name and Email
- Unit listing and price
- Amenities

# Detailed plans
See [`docs/plans/`](docs/plans/00-overview.md) for stage-by-stage design docs:
- [Overview](docs/plans/00-overview.md)
- [Search stage](docs/plans/01-search-stage.md)
- [Review stage](docs/plans/02-review-stage.md)
- [Report synthesis](docs/plans/03-report-synthesis.md)
- [Email automation](docs/plans/04-email-automation.md)
- [Data model](docs/plans/data-model.md)
- [Anti-bot bypass](docs/plans/anti-bot-bypass.md)
