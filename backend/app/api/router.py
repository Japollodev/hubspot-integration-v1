"""Aggregates all API route modules. Everything here is mounted under /api."""

from fastapi import APIRouter

from app.api.routes import contacts, health, openai, openrouter, uploads

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(contacts.router)
api_router.include_router(uploads.router)
api_router.include_router(openai.router)
api_router.include_router(openrouter.router)
