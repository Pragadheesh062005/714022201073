# FastAPI URL Shortener Microservice

A lightweight URL shortener microservice built with **FastAPI**.  
It supports custom or auto-generated shortcodes, link expiry, and basic analytics.

---

## 🚀 Features
- Shorten long URLs with optional custom shortcode
- Default expiry: **30 minutes** (configurable)
- Redirect short link → original URL
- Analytics: total clicks, referrer, timestamp, geo-location
- Custom logging middleware (logs requests, responses, errors)
- SQLite persistence

---

## 📦 Requirements
- Python 3.9+
- FastAPI
- Uvicorn
- Pydantic

Install dependencies:

```bash
pip install -r requirements.txt
