"""Vercel serverless funksiyasi: barcha /api/* va "/" so'rovlari shu yerga keladi."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import Handler  # noqa: E402


class handler(Handler):  # Vercel aynan `handler` nomli klassni qidiradi
    pass
