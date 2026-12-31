"""Tests for bias-compensated, online-learned AC overdrive."""

from __future__ import annotations

from custom_components.roommind.control.ac_overdrive import ACOverdriveManager


def test_bedroom_intake_bias_compensated_overdrive() -> None:
    """Room at 19.6°C vs 21.0°C target with AC reading 22.2°C should overdrive sensibly."""
    mgr = ACOverdriveManager()

    planned, diag = mgr.plan_setpoint(
        "climate.tcl_air_conditioner_2",
        target_c=21.0,
        room_temp_c=19.6,
        ac_internal_temp_c=22.2,
        demand=1.0,
        heating=True,
        limit_c=31.0,
        max_offset_c=6.0,
    )

    # Neutral setpoint to overcome +2.6°C intake plume alone is ~22.7-23.6°C,
    # plus deadband (0.5) + gain*err (1.2*1.4=1.68) => ~24.9°C (not 21.0°C and not 31.0°C).
    assert 24.0 <= planned <= 26.5
    assert diag["intake_bias_c"] > 1.5
    assert diag["commanded_setpoint_c"] == round(planned, 1)


def test_cooling_symmetry_and_max_offset_clamp() -> None:
    """Cooling compensates negative AC intake bias and honors max_offset_c cap."""
    mgr = ACOverdriveManager()

    planned, diag = mgr.plan_setpoint(
        "climate.ac",
        target_c=24.0,
        room_temp_c=26.5,
        ac_internal_temp_c=21.0,
        demand=1.0,
        heating=False,
        limit_c=16.0,
        max_offset_c=4.0,
    )

    assert planned == 20.0
    assert diag["drive_offset_c"] == 4.0


def test_online_stalled_heating_learns_higher_trim_and_overshoot_backs_off() -> None:
    """Stalled warming steps up trim/deadband; overshoot steps trim down and softens gain."""
    mgr = ACOverdriveManager()
    eid = "climate.tcl_air_conditioner_2"

    # t=0: establish baseline active observation at 19.6°C
    mgr.observe_response(
        eid,
        room_temp_c=19.6,
        target_c=21.0,
        ac_internal_temp_c=22.2,
        heating=True,
        active=True,
        outdoor_temp_c=10.0,
        alpha=0.05,
        now_ts=1000.0,
    )
    # t=+300s (5 min): still 19.6°C -> stalled progress -> trim & deadband should increase
    stalled = mgr.observe_response(
        eid,
        room_temp_c=19.6,
        target_c=21.0,
        ac_internal_temp_c=22.2,
        heating=True,
        active=True,
        outdoor_temp_c=19.6,
        alpha=0.0,
        now_ts=1300.0,
    )
    assert stalled.integral_trim_c > 0.0
    assert stalled.deadband_c > 0.5
    assert stalled.samples == 1

    # t=+600s: room overshoots to 21.5°C (> target + 0.3) -> trim drops & gain softens
    overshot = mgr.observe_response(
        eid,
        room_temp_c=21.5,
        target_c=21.0,
        ac_internal_temp_c=23.5,
        heating=True,
        active=True,
        outdoor_temp_c=10.0,
        alpha=0.05,
        now_ts=1600.0,
    )
    assert overshot.integral_trim_c < stalled.integral_trim_c
    assert overshot.response_gain < stalled.response_gain


def test_dead_time_projection_tapers_setpoint_before_overshoot() -> None:
    """Dead-time lookahead reduces setpoint before reaching target to prevent overshoot."""
    mgr = ACOverdriveManager()
    no_lag, _ = mgr.plan_setpoint(
        "climate.tcl_air_conditioner_2",
        target_c=23.0,
        room_temp_c=22.0,
        ac_internal_temp_c=26.0,
        demand=1.0,
        heating=True,
        limit_c=30.0,
        max_offset_c=6.0,
    )
    with_lag, _ = mgr.plan_setpoint(
        "climate.tcl_air_conditioner_2",
        target_c=23.0,
        room_temp_c=22.0,
        ac_internal_temp_c=26.0,
        demand=1.0,
        heating=True,
        limit_c=30.0,
        max_offset_c=6.0,
        heating_rate_c_per_min=0.18,
        dead_time_minutes=6.0,
    )
    assert with_lag < no_lag


def test_estimate_dead_time_and_fopdt_prediction() -> None:
    """FOPDT dead-time estimator reproduces observed transport lag."""
    from custom_components.roommind.control.thermal_model import RCModel, estimate_dead_time_minutes

    samples = [
        (0.0, 15.5),
        (180.0, 15.5),
        (360.0, 15.5),
        (540.0, 16.0),
        (720.0, 16.6),
    ]
    lag = estimate_dead_time_minutes(samples, command_ts=0.0, heating=True)
    assert lag == 6.0

    model = RCModel(C=1.0, U=0.025, Q_heat=13.0, Q_cool=1.0, dead_time_minutes=6.0)
    t_lag = model.predict_with_dead_time(15.5, 2.1, 13.0, 6.0, prior_Q_active=0.0)
    t_no_lag = model.predict(15.5, 2.1, 13.0, 6.0)
    assert t_lag < t_no_lag


def test_mpc_optimizer_penalizes_active_heating_overshoot_inside_deadband() -> None:
    """Active heating overshoot above heat_target + deadband incurs extra cost."""
    from custom_components.roommind.const import MODE_HEATING
    from custom_components.roommind.control.mpc_optimizer import MPCOptimizer
    from custom_components.roommind.control.thermal_model import RCModel

    model = RCModel(C=1.0, U=0.025, Q_heat=13.0, Q_cool=1.0)
    opt_sym = MPCOptimizer(model=model, w_overshoot_multiplier=1.0)
    opt_asym = MPCOptimizer(model=model, w_overshoot_multiplier=2.5)
    c_sym = opt_sym._evaluate_action(MODE_HEATING, 23.0, 2.0, 23.0, 26.0, [2.0] * 6, [23.0] * 6, [26.0] * 6, 5.0)
    c_asym = opt_asym._evaluate_action(MODE_HEATING, 23.0, 2.0, 23.0, 26.0, [2.0] * 6, [23.0] * 6, [26.0] * 6, 5.0)
    assert c_asym > c_sym


def test_ac_overdrive_serialization_roundtrip() -> None:
    """Persisted overdrive parameters survive to_dict / from_dict cleanly."""
    mgr = ACOverdriveManager()
    mgr.observe_response(
        "climate.ac",
        room_temp_c=19.6,
        target_c=21.0,
        ac_internal_temp_c=22.2,
        heating=True,
        active=True,
        now_ts=100.0,
    )
    mgr.observe_response(
        "climate.ac",
        room_temp_c=19.6,
        target_c=21.0,
        ac_internal_temp_c=22.2,
        heating=True,
        active=True,
        now_ts=400.0,
    )

    restored = ACOverdriveManager.from_dict(mgr.to_dict())
    s1 = mgr.get_state("climate.ac")
    s2 = restored.get_state("climate.ac")
    assert round(s1.intake_bias_c, 3) == round(s2.intake_bias_c, 3)
    assert round(s1.deadband_c, 3) == round(s2.deadband_c, 3)
    assert s1.samples == s2.samples


def test_record_dead_time_episode_guardrails_and_manual_precedence() -> None:
    """Guarded learner rejects noisy starts, rate-limits updates, and defers to manual lag."""
    mgr = ACOverdriveManager()
    eid = "climate.tcl_air_conditioner_2"

    # Reject window open, unstable pre-slope, low progress, mode change, out-of-range lag
    assert (
        mgr.record_dead_time_episode(
            eid, heating=True, measured_lag_min=6.0, progress_c=2.0, window_open=True
        ).dead_time_heat_min
        is None
    )
    assert (
        mgr.record_dead_time_episode(
            eid, heating=True, measured_lag_min=6.0, progress_c=2.0, mode_changed=True
        ).dead_time_heat_min
        is None
    )
    assert (
        mgr.record_dead_time_episode(
            eid, heating=True, measured_lag_min=6.0, progress_c=2.0, pre_slope_c_per_min=0.05
        ).dead_time_heat_min
        is None
    )
    assert (
        mgr.record_dead_time_episode(eid, heating=True, measured_lag_min=6.0, progress_c=0.4).dead_time_heat_min is None
    )
    assert (
        mgr.record_dead_time_episode(eid, heating=True, measured_lag_min=15.0, progress_c=2.0).dead_time_heat_min
        is None
    )

    # Accept clean heating episode (6.0 min) and cooling episode (3.0 min) independently
    st = mgr.record_dead_time_episode(eid, heating=True, measured_lag_min=6.0, progress_c=2.4)
    assert st.dead_time_heat_min == 6.0
    assert st.dead_time_cool_min is None
    st = mgr.record_dead_time_episode(eid, heating=False, measured_lag_min=3.0, progress_c=1.8)
    assert st.dead_time_cool_min == 3.0

    # Large outlier (11.0) shifts median to 8.5, but step-limit caps jump at +1.0 -> 7.0
    st = mgr.record_dead_time_episode(eid, heating=True, measured_lag_min=11.0, progress_c=2.0)
    assert st.dead_time_heat_min == 7.0

    # Fallback uses learned lag when manual=0; manual overrides when > 0
    _, diag_learned = mgr.plan_setpoint(
        eid, target_c=23.0, room_temp_c=22.0, ac_internal_temp_c=26.0, demand=1.0, heating=True, limit_c=30.0
    )
    assert diag_learned["dead_time_source"] == "learned"
    assert diag_learned["dead_time_min"] == 7.0

    _, diag_manual = mgr.plan_setpoint(
        eid,
        target_c=23.0,
        room_temp_c=22.0,
        ac_internal_temp_c=26.0,
        demand=1.0,
        heating=True,
        limit_c=30.0,
        dead_time_minutes=4.5,
    )
    assert diag_manual["dead_time_source"] == "manual"
    assert diag_manual["dead_time_min"] == 4.5

    # Roundtrip preserves learned dead-time values
    restored = ACOverdriveManager.from_dict(mgr.to_dict())
    assert restored.get_state(eid).dead_time_heat_min == 7.0
    assert restored.get_state(eid).dead_time_cool_min == 3.0


def _make_episode_tracker():
    from custom_components.roommind.control.dead_time_tracker import DeadTimeEpisodeTracker

    return DeadTimeEpisodeTracker(), ACOverdriveManager()


def test_tracker_harvests_clean_dead_time_episode_and_ignores_noise_tick() -> None:
    """Clean idle->heating run harvests FOPDT lag once and ignores a 0.1C tick."""
    tracker, mgr = _make_episode_tracker()
    eid = "climate.bedroom_ac"

    # Establish steady pre-start baseline while idle (0.0 C/min drift)
    for ts, temp in [(0.0, 16.0), (120.0, 16.0), (240.0, 16.0), (360.0, 16.0)]:
        tracker.observe(
            area_id="wo_shi",
            entity_id=eid,
            room_temp_c=temp,
            active_mode=None,
            window_open=False,
            now_ts=ts,
            overdrive_manager=mgr,
        )

    # Start heating at t=480; t=600 ticks +0.1C (0.05 C/min < 0.06 noise floor); ramp starts at t=720 (+0.3C)
    run = [
        (480.0, 16.0),
        (600.0, 16.1),
        (720.0, 16.1),
        (840.0, 16.4),
        (960.0, 16.8),
        (1080.0, 17.1),
        (1200.0, 17.5),
    ]
    for ts, temp in run:
        tracker.observe(
            area_id="wo_shi",
            entity_id=eid,
            room_temp_c=temp,
            active_mode="heating",
            window_open=False,
            now_ts=ts,
            overdrive_manager=mgr,
        )

    st = mgr.get_state(eid)
    # Ramp began between t=720 (lag=4.0m) and t=840 (lag=6.0m); recorded exactly once
    assert st.dead_time_heat_min == 4.0
    assert st.dead_time_heat_samples == (4.0,)

    tracker.remove_room("wo_shi")
    assert tracker._episodes == {}
    assert tracker._last_active == {}
    assert tracker._pre_history == {}


def test_tracker_rejects_dirty_dead_time_episodes_and_mid_run_restart() -> None:
    """Mid-run start, window open, mode flip, and strong pre-drift must not learn lag."""
    tracker, mgr = _make_episode_tracker()
    eid = "climate.bedroom_ac"

    # First observation already heating (simulates HA restart mid-run)
    tracker.observe(
        area_id="wo_shi",
        entity_id=eid,
        room_temp_c=16.0,
        active_mode="heating",
        window_open=False,
        now_ts=0.0,
        overdrive_manager=mgr,
    )
    tracker.observe(
        area_id="wo_shi",
        entity_id=eid,
        room_temp_c=17.5,
        active_mode="heating",
        window_open=False,
        now_ts=600.0,
        overdrive_manager=mgr,
    )
    assert mgr.get_state(eid).dead_time_heat_min is None

    # Steady idle baseline then window opens mid-run
    for ts in (700.0, 820.0, 940.0, 1060.0):
        tracker.observe(
            area_id="wo_shi",
            entity_id=eid,
            room_temp_c=16.0,
            active_mode=None,
            window_open=False,
            now_ts=ts,
            overdrive_manager=mgr,
        )
    tracker.observe(
        area_id="wo_shi",
        entity_id=eid,
        room_temp_c=16.0,
        active_mode="heating",
        window_open=False,
        now_ts=1180.0,
        overdrive_manager=mgr,
    )
    tracker.observe(
        area_id="wo_shi",
        entity_id=eid,
        room_temp_c=16.4,
        active_mode="heating",
        window_open=True,
        now_ts=1300.0,
        overdrive_manager=mgr,
    )
    tracker.observe(
        area_id="wo_shi",
        entity_id=eid,
        room_temp_c=17.2,
        active_mode="heating",
        window_open=False,
        now_ts=1420.0,
        overdrive_manager=mgr,
    )
    assert mgr.get_state(eid).dead_time_heat_min is None

    # Reset idle, then mode switches heating -> cooling mid-run
    tracker.observe(
        area_id="wo_shi",
        entity_id=eid,
        room_temp_c=16.0,
        active_mode=None,
        window_open=False,
        now_ts=1500.0,
        overdrive_manager=mgr,
    )
    tracker.observe(
        area_id="wo_shi",
        entity_id=eid,
        room_temp_c=16.0,
        active_mode="heating",
        window_open=False,
        now_ts=1620.0,
        overdrive_manager=mgr,
    )
    tracker.observe(
        area_id="wo_shi",
        entity_id=eid,
        room_temp_c=16.0,
        active_mode="cooling",
        window_open=False,
        now_ts=1740.0,
        overdrive_manager=mgr,
    )
    tracker.observe(
        area_id="wo_shi",
        entity_id=eid,
        room_temp_c=17.2,
        active_mode="heating",
        window_open=False,
        now_ts=1860.0,
        overdrive_manager=mgr,
    )
    assert mgr.get_state(eid).dead_time_heat_min is None

    # Strong pre-start cooling drift (-0.5C in 10m = -0.05 C/min) must be rejected
    for ts, temp in [(2000.0, 17.0), (2300.0, 16.75), (2600.0, 16.5)]:
        tracker.observe(
            area_id="wo_shi",
            entity_id=eid,
            room_temp_c=temp,
            active_mode=None,
            window_open=False,
            now_ts=ts,
            overdrive_manager=mgr,
        )
    for ts, temp in [(2720.0, 16.5), (2840.0, 16.5), (2960.0, 16.9), (3080.0, 17.6)]:
        tracker.observe(
            area_id="wo_shi",
            entity_id=eid,
            room_temp_c=temp,
            active_mode="heating",
            window_open=False,
            now_ts=ts,
            overdrive_manager=mgr,
        )
    assert mgr.get_state(eid).dead_time_heat_min is None
