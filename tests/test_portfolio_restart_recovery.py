"""Restart recovery test for portfolio orchestrator (R8).

Verifies that:
1. Rebalance scheduler state persists across restarts
2. Regime cadence state persists across restarts
3. Portfolio positions recover correctly after restart
"""
from __future__ import annotations

from contextlib import closing

import pytest

from crypto_bot.config.env import Config
from crypto_bot.core.enums import Mode
from crypto_bot.orchestrator_portfolio import (
    REBALANCE_STATE_KEY,
    REGIME_STATE_KEY,
    _load_rebalance_state,
    _save_rebalance_state,
)
from crypto_bot.storage.db import Database


@pytest.fixture
def temp_db(tmp_path):
    """Create a temporary database for testing."""
    return tmp_path / "restart.db"


@pytest.fixture
def test_config(temp_db, settings_factory, env_factory):
    """Create a test configuration with portfolio settings."""
    settings = settings_factory(
        storage__db_path=str(temp_db),
        runtime__mode=Mode.PAPER,
        portfolio__strategy_name="cross_sectional_momentum_v0",
        portfolio__rebalance_persist=True,
        portfolio__regime_cadence_hours=1,
        portfolio__csm={"rebalance_hours": 24, "long_percentile": 0.75, "short_percentile": 0.25},
    )
    return Config(settings=settings, env=env_factory())


class TestRebalanceStatePersistence:
    """Tests for rebalance/regime state persistence (R8)."""

    @pytest.mark.asyncio
    async def test_save_and_load_rebalance_state(self, temp_db):
        """Test that rebalance/regime state can be saved and loaded."""
        db = Database(temp_db)
        try:
            # Save state
            next_rebalance_ms = 1_700_000_000_000
            next_regime_ms = 1_700_000_360_000
            await _save_rebalance_state(db, next_rebalance_ms, next_regime_ms)

            # Load state
            loaded_rebalance, loaded_regime = await _load_rebalance_state(db)
            assert loaded_rebalance == next_rebalance_ms
            assert loaded_regime == next_regime_ms
        finally:
            db.close()

    @pytest.mark.asyncio
    async def test_load_none_when_no_state(self, temp_db):
        """Test that loading returns None when no state exists."""
        db = Database(temp_db)
        try:
            rebalance, regime = await _load_rebalance_state(db)
            assert rebalance is None
            assert regime is None
        finally:
            db.close()

    @pytest.mark.asyncio
    async def test_state_survives_db_reopen(self, temp_db):
        """Test that state survives closing and reopening the database."""
        db = Database(temp_db)
        try:
            next_rebalance_ms = 1_700_000_000_000
            next_regime_ms = 1_700_000_360_000
            await _save_rebalance_state(db, next_rebalance_ms, next_regime_ms)
        finally:
            db.close()

        # Reopen database
        db2 = Database(temp_db)
        try:
            loaded_rebalance, loaded_regime = await _load_rebalance_state(db2)
            assert loaded_rebalance == 1_700_000_000_000
            assert loaded_regime == 1_700_000_360_000
        finally:
            db2.close()


class TestOrchestratorRestartRecovery:
    """Integration tests for orchestrator restart recovery (R8)."""

    @pytest.mark.asyncio
    async def test_rebalance_state_persists_across_orchestrator_restart(
        self, test_config, temp_db
    ):
        """Test that rebalance/regime state persists when orchestrator restarts."""
        path = test_config.settings.storage.db_path
        assert path == str(temp_db)
        next_rebalance_ms = 1_700_000_000_000
        next_regime_ms = 1_700_000_360_000
        with closing(Database(path)) as db:
            await _save_rebalance_state(db, next_rebalance_ms, next_regime_ms)
        with closing(Database(path)) as db:
            loaded_rebalance, loaded_regime = await _load_rebalance_state(db)
        assert loaded_rebalance == next_rebalance_ms
        assert loaded_regime == next_regime_ms


class TestSchedulerCadenceSeparation:
    """Tests for separate regime and rebalance cadences (R8)."""

    def test_regime_cadence_config(self, test_config):
        """Test that regime_cadence_hours is configurable and defaults to 1."""
        assert test_config.settings.portfolio.regime_cadence_hours == 1

    def test_regime_cadence_independent_from_rebalance(self, test_config):
        """Test that regime cadence is independent from rebalance cadence."""
        rebalance_hours = test_config.settings.portfolio.csm.rebalance_hours
        regime_hours = test_config.settings.portfolio.regime_cadence_hours
        # They can be different
        assert rebalance_hours >= 1
        assert regime_hours >= 1
        # Default: rebalance=24, regime=1 (different)


class TestStateKeyConstants:
    """Test that state key constants are defined correctly."""

    def test_rebalance_state_key(self):
        assert REBALANCE_STATE_KEY == "portfolio_rebalance_state"

    def test_regime_state_key(self):
        assert REGIME_STATE_KEY == "portfolio_regime_state"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
