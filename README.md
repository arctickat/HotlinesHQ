# Hotlines HQ Dashboard

## Setup

```bash
cd C:\Users\Jamie\Desktop\HotlinesHQ
pip install -r requirements.txt
python app.py
```

Then open http://localhost:5000

## Features

- **Dashboard** — Live stat cards, weekly activity chart, project progress, ticket table, activity feed
- **Team Directory** — Searchable/filterable team member cards with status indicators
- **Projects** — Kanban board with drag-and-drop between columns
- **Dark Mode** — Persistent light/dark toggle stored in localStorage

## Project Structure

```
hotlineshq/
├── app.py                  # Flask app (routes + mock data)
├── requirements.txt        # Dependencies
├── README.md               # This file
├── static/
│   ├── style.css           # All styles, theming, responsive layout
│   └── app.js              # Theme toggle, API fetches, Kanban DnD, search/filter
└── templates/
    ├── base.html           # Shared sidebar + topbar layout
    ├── dashboard.html      # Main dashboard page
    ├── team.html           # Team directory page
    └── projects.html       # Kanban project board
```

## Notes

- No database required — all data is in-memory mock data in `app.py`
- Requires Python 3.8+ and Flask 3.0+
