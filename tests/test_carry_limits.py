"""Task 7: configuration and atomic admission of the target book."""

import pytest

from crypto_bot.config.schemas import Settings
from crypto_bot.config.settings import load_settings
from crypto_bot.core.enums import Mode, Side
from crypto_bot.pipeline.factory import build_portfolio_risk_engine
from crypto_bot.portfolio.models import PortfolioIntent, PortfolioState, PositionIntent

BTC, ETH = "BTC/USDT", "ETH/USDT"
TICK = 1_704_070_800_000


@pytest.fixture
def settings(tmp_path):
    return load_settings(
        "config/funding_basis.yaml", env_path=tmp_path / ".env",
        universe_path=tmp_path / "universe.yaml",
    ).settings


@pytest.mark.parametrize("symbols", [(BTC,), (ETH,), (BTC, ETH), (ETH, BTC)])
def test_complete_book_unchanged(settings, symbols):
    engine = build_portfolio_risk_engine(settings)
    assert engine.limits.enable_correlation_filter
    assert settings.risk.max_open_positions == 4
    assert engine.accepts_pair_book(symbols, TICK, 10_000)


@pytest.mark.parametrize(("field", "limit"), [
    ("max_positions", 3), ("max_position_weight", 0.4749),
    ("max_gross_exposure", 1.8999), ("max_leverage", 1.8999),
    ("maintenance_margin_buffer_pct", 0.0001),
])
def test_reject_partial_or_rescaled_book(settings, field, limit):
    setattr(settings.portfolio.risk, field, limit)
    assert not build_portfolio_risk_engine(settings).accepts_pair_book((BTC, ETH), TICK, 10_000)


def test_same_side_limit_counts_pairs_not_legs(settings):
    settings.risk.max_correlated_positions = 1
    engine = build_portfolio_risk_engine(settings)
    assert engine.accepts_pair_book((BTC,), TICK, 10_000)
    assert not engine.accepts_pair_book((BTC, ETH), TICK, 10_000)


def test_risk_results_keep_each_market_in_input_order(settings):
    settings.portfolio.risk.max_positions = 1
    settings.portfolio.risk.max_net_exposure = 1.0
    target = PortfolioIntent(TICK, (
        PositionIntent(BTC, Side.LONG, 0.475, "1h", market="spot"),
        PositionIntent(BTC, Side.SHORT, 0.475, "1h"),
    ))
    state = PortfolioState(TICK, Mode.PAPER, 10_000, 10_000)
    report = build_portfolio_risk_engine(settings).evaluate(target, state)
    assert [(r.market, r.accepted) for r in report.position_results] == [
        ("spot", True), ("linear", False),
    ]


def test_market_round_trip_and_legacy_default():
    spot = PositionIntent(BTC, Side.LONG, 0.475, "1h", market="spot")
    linear = PositionIntent(BTC, Side.SHORT, 0.475, "1h")
    assert "market" not in linear.to_dict()
    target = PortfolioIntent(TICK, (spot, linear))
    assert PortfolioIntent.from_dict(target.to_dict()) == target
    with pytest.raises(ValueError, match="unique"):
        PortfolioIntent(TICK, (spot, spot))


@pytest.mark.parametrize("variant,failed", [("V1", False), ("V0", True)])
def test_selection_follows_g3(settings, variant, failed):
    data = settings.model_dump()
    data["portfolio"]["cash_and_carry"].update(variant=variant, v0_g3_failed=failed)
    with pytest.raises(ValueError, match="G3"):
        Settings.model_validate(data)


def test_reject_non_neutral_regime(settings):
    data = settings.model_dump()
    data["regime"]["strategy_overrides"]["cash_and_carry_v0"]["exposure_range_low_vol"] = 0.5
    with pytest.raises(ValueError, match="neutral"):
        Settings.model_validate(data)
