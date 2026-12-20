import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ..v07.solution import DOCS, fuse


def verify(doc_id, quote, retrieved, docs=DOCS):
    if not isinstance(quote, str) or not quote.strip():
        return False
    return bool(doc_id in retrieved and doc_id in docs
                and quote in docs[doc_id])


def choose(models):
    for model in models[:2]:
        try:
            return model()
        except TimeoutError:
            continue
    raise TimeoutError("没有可用的候选模型")


@asynccontextmanager
async def lifespan(app):
    app.state.sources = fuse(["B", "A"], ["A"])
    try:
        yield
    finally:
        app.state.sources = []


async def demo():
    app = FastAPI(lifespan=lifespan)
    async with app.router.lifespan_context(app):
        quote = choose([lambda: "只累计明细行"])
        return verify("A", quote, app.state.sources)


if __name__ == "__main__":
    print(asyncio.run(demo()))
