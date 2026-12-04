"""Property details, photos, suggestion helper, and lease packet PDF routes."""

import asyncio

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from leadpulse.fair_housing import PROTECTED
from leadpulse.models import Conflict, DetailSuggestionRequest, NotFound, Property
from leadpulse.photos import MAX_PHOTO_BYTES, MAX_PHOTOS
from leadpulse.profiles import Profile, template, warnings
from leadpulse.routes import AppContext


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()

    def profile_view(profile: Profile, seeded: bool = False) -> dict:
        return {
            "fields": template(),
            "profile": profile.model_dump(mode="json"),
            "seeded": seeded,
            "warnings": warnings(profile),
            "protected_pattern": PROTECTED.pattern,
            "limits": {"photos": MAX_PHOTOS, "photo_bytes": MAX_PHOTO_BYTES},
        }

    @api.post("/api/properties/{property_id}/suggest")
    def suggest_detail(property_id: Property, req: DetailSuggestionRequest):
        """Propose the property-details field a manager's answer fits. Saves nothing."""
        try:
            return ctx.svc().profiles.suggest_detail(property_id, req.question, req.answer)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @api.get("/api/properties/{property_id}/profile")
    def property_profile(property_id: Property):
        """The property details the console edits; a first draft from the lease when unsaved."""
        profile, seeded = ctx.svc().profiles.draft(property_id)
        return profile_view(profile, seeded)

    @api.put("/api/properties/{property_id}/profile")
    def save_property_profile(property_id: Property, profile: Profile):
        """Save an edit made from ``revision``; answers use it from the next inquiry on."""
        try:
            return profile_view(ctx.svc().profiles.save(property_id, profile))
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/api/properties/{property_id}/photos")
    async def upload_photo(
        property_id: Property, request: Request, name: str = "", caption: str = ""
    ):
        """Add one photo: raw JPEG, PNG or WebP bytes (at most 5 MB)."""
        if int(request.headers.get("content-length") or 0) > MAX_PHOTO_BYTES:
            raise HTTPException(413, "Photos can be at most 5 MB")
        data = await request.body()
        try:
            profile = await asyncio.to_thread(
                ctx.svc().profiles.add_photo, property_id, name[:120], caption[:120], data
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return profile_view(profile)

    @api.get("/api/properties/{property_id}/photos/{photo_id}")
    def photo(property_id: Property, photo_id: str):
        try:
            item, data = ctx.svc().profiles.photo(property_id, photo_id)
        except NotFound as exc:
            raise HTTPException(404, "Photo not found") from exc
        return Response(
            data, media_type=item.content_type, headers={"Cache-Control": "private, max-age=3600"}
        )

    @api.delete("/api/properties/{property_id}/photos/{photo_id}")
    def delete_photo(property_id: Property, photo_id: str):
        try:
            return profile_view(ctx.svc().profiles.remove_photo(property_id, photo_id))
        except NotFound as exc:
            raise HTTPException(404, "Photo not found") from exc

    @api.get("/api/documents/{property_id}")
    def documents(property_id: Property):
        manifest = ctx.svc().book.manifest(property_id)
        return [
            {
                "slug": d["slug"],
                "title": d["title"],
                "pages": d["pages"],
                "template": d["template"],
                "url": f"/api/documents/{property_id}/{d['slug']}",
            }
            for d in manifest["documents"]
        ]

    @api.get("/api/documents/{property_id}/{slug}")
    def document(property_id: Property, slug: str):
        try:
            data = ctx.svc().book.document(property_id, slug)
        except KeyError as exc:
            raise HTTPException(404, "Unknown document") from exc
        return Response(data, media_type="application/pdf")

    return api
