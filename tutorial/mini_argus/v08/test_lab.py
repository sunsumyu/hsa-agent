import os

if os.environ.get("MINI_STARTER") == "v08":
    from . import starter as lab
else:
    from . import solution as lab


def test_citation():
    assert lab.asyncio.run(lab.demo())
    assert not lab.verify("A", "", ["A"])
    assert not lab.verify("A", "只累计明细行", [])
    assert not lab.verify("A", "数量表示盒数", ["A", "B"])


def test_fallback_and_cleanup():
    def slow():
        raise TimeoutError

    assert lab.choose([slow, lambda: "backup"]) == "backup"

    async def check():
        app = lab.FastAPI(lifespan=lab.lifespan)
        try:
            async with app.router.lifespan_context(app):
                assert app.state.sources == ["A", "B"]
                raise TimeoutError
        except TimeoutError:
            assert app.state.sources == []
    lab.asyncio.run(check())


def test_malformed_quote_is_rejected():
    for quote in [None, 3220, {"text": "只累计明细行"}, "   "]:
        assert not lab.verify("A", quote, ["A"])
