"""Tests for adjacent-room coupling estimation."""

from custom_components.roommind.managers.room_coupling_manager import RoomCouplingManager


def test_updates_positive_coupling_when_door_open_and_temperatures_diverge():
    mgr = RoomCouplingManager()

    observation = mgr.update(
        room_id="bedroom",
        adjacent_room_id="hall",
        room_temp=26.0,
        adjacent_temp=22.0,
        room_slope_c_per_h=-0.4,
        outdoor_temp=30.0,
        outdoor_alpha=0.05,
        gate=1.0,
    )

    assert observation.k > 0
    assert observation.confidence > 0


def test_inactive_or_small_delta_does_not_update_coupling():
    mgr = RoomCouplingManager()

    observation = mgr.update(
        room_id="bedroom",
        adjacent_room_id="hall",
        room_temp=22.1,
        adjacent_temp=22.0,
        room_slope_c_per_h=0.0,
        outdoor_temp=22.0,
        outdoor_alpha=0.05,
        gate=1.0,
    )

    assert observation.confidence == 0


def test_active_hvac_or_open_window_rejected_and_persistence_roundtrips():
    mgr = RoomCouplingManager()

    # Active HVAC and open-window slopes must never train coupling k.
    assert (
        mgr.update(
            room_id="wo_shi",
            adjacent_room_id="wo_shi_2",
            room_temp=16.0,
            adjacent_temp=22.0,
            room_slope_c_per_h=4.0,
            outdoor_temp=2.0,
            outdoor_alpha=0.05,
            gate=1.0,
            idle=False,
        ).confidence
        == 0.0
    )
    assert (
        mgr.update(
            room_id="wo_shi",
            adjacent_room_id="wo_shi_2",
            room_temp=16.0,
            adjacent_temp=22.0,
            room_slope_c_per_h=2.0,
            outdoor_temp=2.0,
            outdoor_alpha=0.05,
            gate=1.0,
            idle=True,
            window_open=True,
        ).confidence
        == 0.0
    )

    obs = mgr.update(
        room_id="wo_shi",
        adjacent_room_id="ke_ting",
        room_temp=17.0,
        adjacent_temp=14.5,
        room_slope_c_per_h=-1.5,
        outdoor_temp=5.0,
        outdoor_alpha=0.05,
        gate=1.0,
        idle=True,
        window_open=False,
    )
    assert obs.k > 0.0
    restored = RoomCouplingManager.from_dict(mgr.to_dict())
    assert restored.observations_for("wo_shi") == [obs]

    restored.remove_room("ke_ting")
    assert restored.observations_for("wo_shi") == []
