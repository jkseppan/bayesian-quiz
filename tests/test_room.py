"""Tests for the simulated room used to choose Scale."""

import math

import pytest

from bayesian_quiz.room import (
    BAND,
    FACTOR_SCALES,
    informed_sigma_from_panel,
    nice_scales,
    simulate_room,
    suggest_scale,
)


class TestSimulateRoom:
    def test_is_deterministic(self):
        assert simulate_room(3.0, 5.0) == simulate_room(3.0, 5.0)

    def test_better_informed_players_score_more(self):
        room = simulate_room(3.0, 5.0)
        assert room.median["well-informed"] > room.median["typical"] > room.median["guessing"]

    def test_points_only_depend_on_sigma_over_scale(self):
        small = simulate_room(1.0, 2.0)
        large = simulate_room(1000.0, 2000.0)
        assert small.informed == pytest.approx(large.informed)

    def test_larger_scale_is_more_forgiving(self):
        assert simulate_room(3.0, 10.0).informed > simulate_room(3.0, 2.0).informed

    def test_quartiles_bracket_the_median(self):
        room = simulate_room(3.0, 5.0)
        for name in room.median:
            assert room.low[name] <= room.median[name] <= room.high[name]

    @pytest.mark.parametrize(("sigma", "scale"), [(0, 1), (-1, 1), (1, 0), (math.inf, 1)])
    def test_rejects_bad_input(self, sigma, scale):
        with pytest.raises(ValueError, match="must be positive"):
            simulate_room(sigma, scale)


class TestSuggestScale:
    @pytest.mark.parametrize("sigma", [0.004, 0.37, 1.0, 12.0, 250.0, 9.9e6])
    def test_informed_player_lands_in_band(self, sigma):
        room = suggest_scale(sigma)
        assert BAND[0] <= room.informed <= BAND[1]
        assert room.in_band
        # the grid of round numbers is fine enough to stay near the 75-point target
        assert 65 <= room.informed <= 85

    def test_scale_is_a_round_number(self):
        scale = suggest_scale(12.0).scale
        mantissa = scale / 10 ** math.floor(math.log10(scale))
        assert mantissa == pytest.approx(round(mantissa * 2) / 2)

    def test_scale_grows_with_sigma(self):
        assert suggest_scale(10.0).scale > suggest_scale(1.0).scale


class TestLognormalRoom:
    @pytest.mark.parametrize("factor", [1.1, 1.5, 3.0, 10.0])
    @pytest.mark.parametrize("answer", [0.002, 2300.0, 8e9])
    def test_suggested_scale_lands_near_the_target(self, factor, answer):
        room = suggest_scale(factor, distribution="lognormal", answer=answer)
        assert room.in_band
        assert 65 <= room.informed <= 85

    @pytest.mark.parametrize("factor", [1.01, 1.03, 1.2, 2.0, 5.0, 100.0, 1e6])
    def test_suggested_scale_is_a_round_factor_in_band(self, factor):
        room = suggest_scale(factor, distribution="lognormal")
        assert room.scale in FACTOR_SCALES
        assert min(FACTOR_SCALES) > 1
        assert 65 <= room.informed <= 85

    def test_answer_makes_no_difference(self):
        without = simulate_room(3.0, 5.0, distribution="lognormal")
        for answer in (0.0023, 2300.0, 8e9):
            assert simulate_room(3.0, 5.0, distribution="lognormal", answer=answer) == without

    def test_points_depend_on_log_factor_over_log_scale(self):
        small = simulate_room(3.0, 5.0, distribution="lognormal")
        large = simulate_room(9.0, 25.0, distribution="lognormal")
        assert small.informed == pytest.approx(large.informed)

    def test_better_informed_players_score_more(self):
        room = simulate_room(3.0, 5.0, distribution="lognormal", answer=2300.0)
        assert room.median["well-informed"] > room.median["typical"] > room.median["guessing"]

    def test_narrow_factor_is_like_a_normal_room(self):
        """Times or divide by 1.01 is almost ± 1 %, and Scale 1.015 almost 1.5 %."""
        lognormal = simulate_room(1.01, 1.015, distribution="lognormal", answer=100.0)
        assert lognormal.informed == pytest.approx(simulate_room(1.0, 1.5).informed, abs=1)

    def test_survives_the_widest_factor(self):
        room = simulate_room(1e6, 5.0, distribution="lognormal", answer=1.0)
        assert all(math.isfinite(points) for points in room.median.values())

    @pytest.mark.parametrize("factor", [0.5, 1.0, 2e6, math.inf, math.nan])
    def test_rejects_a_bad_factor(self, factor):
        with pytest.raises(ValueError, match="must be greater than 1"):
            simulate_room(factor, 5.0, distribution="lognormal", answer=1.0)

    @pytest.mark.parametrize("scale", [1.0, 0.5])
    def test_rejects_a_scale_that_is_not_a_factor(self, scale):
        with pytest.raises(ValueError, match="must be more than 1"):
            simulate_room(3.0, scale, distribution="lognormal")

    @pytest.mark.parametrize("answer", [0.0, -1.0, math.inf])
    def test_rejects_an_answer_that_is_not_positive(self, answer):
        with pytest.raises(ValueError, match="positive answer"):
            suggest_scale(3.0, distribution="lognormal", answer=answer)


class TestNiceScales:
    def test_brackets_the_target(self):
        scales = nice_scales(37.0)
        assert min(scales) < 37.0 < max(scales)
        assert 40.0 in scales


class TestPanel:
    def test_calibrated_panel_recovers_its_sigma(self):
        # three panelists each off by exactly their stated sigma
        panel = [(13.0, 3.0), (7.0, 3.0), (13.0, 3.0)]
        assert informed_sigma_from_panel(10.0, panel) == pytest.approx(3.0)

    def test_one_wild_panelist_does_not_decide(self):
        panel = [(11.0, 1.0), (9.0, 1.0), (500.0, 1.0)]
        assert informed_sigma_from_panel(10.0, panel) == pytest.approx(1.0)

    def test_overconfident_panel_gets_a_larger_sigma(self):
        panel = [(20.0, 1.0), (0.0, 1.0), (20.0, 1.0)]
        assert informed_sigma_from_panel(10.0, panel) > 5.0

    def test_empty_panel(self):
        with pytest.raises(ValueError, match="empty panel"):
            informed_sigma_from_panel(1.0, [])
