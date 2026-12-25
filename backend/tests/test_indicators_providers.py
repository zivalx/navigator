"""The CNN and alternative.me providers are thin adapters over
`connectors.fear_greed`: these pin the mapping onto Navigator's dicts.
"""
import connectors
import pytest
from connectors.fear_greed import AlternativeMeClient, CnnFearGreedClient

from app.providers.alternative_me import AlternativeMeFearGreedProvider
from app.providers.cnn import CNNFearGreedProvider

CNN_HOST, CNN_PATH = "production.dataviz.cnn.io", "/index/fearandgreed/graphdata"
ALT_HOST, ALT_PATH = "api.alternative.me", "/fng/"


async def _cnn(web, block):
    web.route(CNN_HOST, CNN_PATH, json={"fear_and_greed": block})
    async with CNNFearGreedProvider() as provider:
        return await provider.get_fear_greed()


async def _alt(web, entries):
    web.route(ALT_HOST, ALT_PATH, json={"data": entries})
    async with AlternativeMeFearGreedProvider() as provider:
        return await provider.get_fear_greed()


@pytest.mark.asyncio
async def test_cnn_maps_score_rating_and_change(web):
    result = await _cnn(web, {"score": 38.0, "rating": "fear", "previous_close": 42.0})

    assert result == {"value": 38.0, "rating": "fear", "change": -4.0}


@pytest.mark.asyncio
async def test_cnn_normalizes_multiword_rating(web):
    result = await _cnn(web, {"score": 92.0, "rating": "extreme greed", "previous_close": 90.0})

    assert result["rating"] == "extreme_greed"
    assert result["change"] == 2.0


@pytest.mark.asyncio
async def test_cnn_without_previous_close_has_no_change(web):
    result = await _cnn(web, {"score": 38.456, "rating": "fear"})

    assert result == {"value": 38.46, "rating": "fear", "change": None}


@pytest.mark.asyncio
async def test_cnn_missing_block_raises(web):
    web.route(CNN_HOST, CNN_PATH, json={})

    async with CNNFearGreedProvider() as provider:
        with pytest.raises(connectors.BadData):
            await provider.get_fear_greed()


@pytest.mark.asyncio
async def test_alternative_me_maps_value_rating_and_change(web):
    result = await _alt(web, [
        {"value": "31", "value_classification": "Fear"},
        {"value": "33", "value_classification": "Fear"},
    ])

    assert result == {"value": 31.0, "rating": "fear", "change": -2.0}
    assert web.calls[-1].url.params["limit"] == "2"


@pytest.mark.asyncio
async def test_alternative_me_normalizes_multiword_classification(web):
    result = await _alt(web, [
        {"value": "10", "value_classification": "Extreme Fear"},
        {"value": "15", "value_classification": "Fear"},
    ])

    assert result["rating"] == "extreme_fear"
    assert result["change"] == -5.0


@pytest.mark.asyncio
async def test_alternative_me_single_entry_has_no_change(web):
    result = await _alt(web, [{"value": "50", "value_classification": "Neutral"}])

    assert result == {"value": 50.0, "rating": "neutral", "change": None}


@pytest.mark.asyncio
async def test_alternative_me_empty_data_raises(web):
    web.route(ALT_HOST, ALT_PATH, json={"data": []})

    async with AlternativeMeFearGreedProvider() as provider:
        with pytest.raises(connectors.BadData):
            await provider.get_fear_greed()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_cls, client_cls", [
    (CNNFearGreedProvider, CnnFearGreedClient),
    (AlternativeMeFearGreedProvider, AlternativeMeClient),
])
async def test_injected_client_is_not_closed(monkeypatch, provider_cls, client_cls):
    client = client_cls()
    closed = []

    async def record_close():
        closed.append(True)

    monkeypatch.setattr(client, "aclose", record_close)

    async with provider_cls(client=client) as provider:
        assert provider.client is client

    assert closed == []
