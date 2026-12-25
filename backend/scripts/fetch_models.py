"""Download the search models into APP_MODEL_CACHE and check that they work."""

import asyncio

from app.adapters.models import build_models
from app.core.config import Settings


async def main() -> None:
    embeddings, reranker = build_models(Settings())
    [vector] = await embeddings.embed(["ready"])
    await reranker.score("ready", ["yes"])
    print(f"models ready, {len(vector)} dimensions")


asyncio.run(main())
