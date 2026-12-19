import asyncio
import random

import httpx
import pytest

from demo import traffic


def test_build_payload_pii_share_zero_and_one():
    rng = random.Random(1)
    assert not traffic.build_payload(rng, 0.0)["question"].endswith(traffic.PII_SUFFIX)
    assert traffic.build_payload(rng, 1.0)["question"].endswith(traffic.PII_SUFFIX)


async def test_forever_mode_never_posts_chaos():
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, json={})

    task = asyncio.create_task(
        traffic.run_traffic(
            0, 0, forever=True, chaos_share=1.0, transport=httpx.MockTransport(handler), seed=3
        )
    )
    while len(paths) < 20:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert "/admin/chaos" not in paths
