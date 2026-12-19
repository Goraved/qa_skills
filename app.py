"""Vercel entrypoint: the Flask app itself lives in corpus_ui."""

from corpus_ui.app import app

__all__ = ["app"]
