"""Strata Studio: Nano Banana (Gemini) image generation + non-destructive Pillow adjustments.

Supports:
- Generating images via Google Gemini image generation API when `GEMINI_API_KEY` is configured,
  or rendering a crisp architectural infographic canvas locally when offline.
- Non-destructive Studio adjustments (`warmth`, `exposure`, `contrast`, `saturation`, `sharpness`)
  controllable both from UI sliders and directly via voice/chat commands
  (e.g. "make it look a little bit warmer, use the actual adjustments in the studio").
"""

from __future__ import annotations

import base64
import hashlib
import textwrap
from pathlib import Path

import httpx
from PIL import Image, ImageDraw, ImageEnhance

from strata.config import StrataConfig, get_data_dir
from strata.providers.keys import KeyPoolManager
from strata.models import StudioAdjustments, StudioAsset, short_id


def _clamp(value: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(value)))


def apply_adjustments_to_image(src_path: Path, dst_path: Path, adj: StudioAdjustments) -> Path:
    """Applies non-destructive color/tone adjustments from original image to rendered output."""
    img = Image.open(src_path).convert("RGB")

    # 1. Warmth: shift Red up and Blue down (or vice-versa for cooler)
    if abs(adj.warmth) > 1e-4:
        r, g, b = img.split()
        r_mult = 1.0 + (adj.warmth * 0.24)
        g_mult = 1.0 + (adj.warmth * 0.04)
        b_mult = 1.0 - (adj.warmth * 0.22)
        r = r.point(lambda p: max(0, min(255, int(p * r_mult))))
        g = g.point(lambda p: max(0, min(255, int(p * g_mult))))
        b = b.point(lambda p: max(0, min(255, int(p * b_mult))))
        img = Image.merge("RGB", (r, g, b))

    # 2. Exposure (brightness)
    if abs(adj.exposure) > 1e-4:
        img = ImageEnhance.Brightness(img).enhance(1.0 + adj.exposure * 0.5)

    # 3. Contrast
    if abs(adj.contrast) > 1e-4:
        img = ImageEnhance.Contrast(img).enhance(1.0 + adj.contrast * 0.5)

    # 4. Saturation (color)
    if abs(adj.saturation) > 1e-4:
        img = ImageEnhance.Color(img).enhance(1.0 + adj.saturation * 0.6)

    # 5. Sharpness
    if abs(adj.sharpness) > 1e-4:
        img = ImageEnhance.Sharpness(img).enhance(1.0 + adj.sharpness * 1.0)

    img.save(dst_path, format="PNG")
    return dst_path


class StudioEngine:
    """Generates and adjusts images inside ~/.strata/studio/."""

    GEMINI_IMAGE_URL = (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-image:generateContent"
    )

    def __init__(self, config: StrataConfig, data_dir: Path | None = None, key_pool: KeyPoolManager | None = None) -> None:
        self.config = config
        self.key_pool = key_pool or KeyPoolManager(config, data_dir)
        self.studio_dir = get_data_dir(data_dir) / "studio"
        self.studio_dir.mkdir(parents=True, exist_ok=True)

    async def generate(self, prompt: str, width: int = 1024, height: int = 576) -> StudioAsset:
        asset_id = short_id("img")
        orig_path = self.studio_dir / f"{asset_id}_orig.png"
        rend_path = self.studio_dir / f"{asset_id}_rend.png"

        provider_used = "local-canvas"
        if self.config.studio_provider == "nano-banana" and self.key_pool.has_any_key("gemini"):
            try:
                img_bytes = await self.key_pool.execute_with_failover(
                    "gemini",
                    lambda key: self._call_nano_banana(key, prompt),
                )
                if img_bytes:
                    orig_path.write_bytes(img_bytes)
                    rend_path.write_bytes(img_bytes)
                    with Image.open(orig_path) as im:
                        width, height = im.size
                    provider_used = "nano-banana"
            except Exception:
                provider_used = "local-canvas"

        if provider_used == "local-canvas":
            self._render_local_infographic(prompt, orig_path, width, height)
            rend_path.write_bytes(orig_path.read_bytes())

        return StudioAsset(
            id=asset_id,
            prompt=prompt,
            provider=provider_used,
            original_path=str(orig_path),
            rendered_path=str(rend_path),
            adjustments=StudioAdjustments(),
            width=width,
            height=height,
        )

    def adjust(self, asset: StudioAsset, updates: dict[str, float], relative: bool = False) -> StudioAsset:
        adj_data = asset.adjustments.model_dump()
        for key in ("warmth", "exposure", "contrast", "saturation", "sharpness"):
            if key in updates:
                new_val = (adj_data[key] + updates[key]) if relative else updates[key]
                adj_data[key] = round(_clamp(new_val), 3)

        asset.adjustments = StudioAdjustments(**adj_data)
        apply_adjustments_to_image(Path(asset.original_path), Path(asset.rendered_path), asset.adjustments)
        return asset

    async def _call_nano_banana(self, api_key: str, prompt: str) -> bytes | None:
        async with httpx.AsyncClient(timeout=35.0) as client:
            resp = await client.post(
                self.GEMINI_IMAGE_URL,
                params={"key": api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseModalities": ["IMAGE"]},
                },
            )
            resp.raise_for_status()
            data = resp.json()
        for cand in data.get("candidates", []):
            for part in cand.get("content", {}).get("parts", []):
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    return base64.b64decode(inline["data"])
        return None

    @staticmethod
    def _render_local_infographic(prompt: str, out_path: Path, width: int, height: int) -> None:
        """Generates a crisp architectural diagram canvas locally when offline."""
        digest = hashlib.sha256(prompt.encode("utf-8")).digest()
        accent = (120 + digest[0] % 95, 145 + digest[1] % 80, 170 + digest[2] % 75)

        img = Image.new("RGB", (width, height), color=(20, 22, 26))
        draw = ImageDraw.Draw(img)

        # Architectural hairline grid
        for x in range(48, width, 64):
            draw.line([(x, 36), (x, height - 36)], fill=(30, 33, 40), width=1)
        for y in range(48, height, 64):
            draw.line([(36, y), (width - 36, y)], fill=(30, 33, 40), width=1)

        # Outer border
        draw.rectangle([36, 36, width - 36, height - 36], outline=(68, 74, 88), width=1)
        draw.rectangle([36, 36, width - 36, 84], fill=(26, 29, 35), outline=(68, 74, 88), width=1)
        draw.text((56, 54), "STRATA STUDIO  //  ARCHITECTURAL CANVAS", fill=(195, 200, 210))

        # Prompt title
        wrapped = textwrap.wrap(prompt.strip(), width=58)[:3]
        y_cursor = 118
        for line in wrapped:
            draw.text((56, y_cursor), line, fill=(240, 242, 246))
            y_cursor += 24

        # Layered architecture nodes representing Strata pipeline
        nodes = [
            ("01  VOICE / INPUT", "Fish Live 3 / Gemini Live", 56),
            ("02  DECISION GATE", "Gemini Decision 2 (5Q)", 292),
            ("03  TOOL ROUTER", "CLI / MCP / Firecrawl", 528),
            ("04  MEMORY", "Distilled Skill Blueprints", 764),
        ]
        for title, sub, nx in nodes:
            draw.rectangle([nx, 240, nx + 204, 380], fill=(25, 28, 34), outline=accent, width=1)
            draw.line([(nx, 276), (nx + 204, 276)], fill=(54, 60, 72), width=1)
            draw.text((nx + 14, 252), title, fill=accent)
            draw.text((nx + 14, 304), sub, fill=(215, 220, 228))

        # Connector lines
        for nx in (260, 496, 732):
            draw.line([(nx, 310), (nx + 32, 310)], fill=accent, width=2)

        # Footer note
        draw.text(
            (56, height - 68),
            "Non-destructive Studio adjustments active: Warmth / Exposure / Contrast / Saturation / Sharpness",
            fill=(136, 142, 156),
        )
        img.save(out_path, format="PNG")
