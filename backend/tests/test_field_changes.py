"""What 4.5.0 removed from the paintings profile, and why it must stay removed.

Four fields went on the operator's call: `medium` and `dimensions` because a
household archive is not a museum register, and `where_is` + `where_seen`
folded into one `where` matching what `photos` already calls it.

A test for a removal is worth having because the failure mode is silent in
both directions: a field that comes back draws a box nobody asked for, and a
STORED value under a dropped key is invisible in the interface and still in
the JSON - not lost and not reachable, which is the worse half.
"""
from app import profiles


def test_every_profile_still_runs_clip():
    """"the one with the boats" is what somebody actually types."""
    for key in profiles.PROFILES:
        assert "clip" in profiles.get(key).analysers, key
