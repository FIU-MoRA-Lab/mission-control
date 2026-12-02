# T1 route with wider waypoint spacing

Load `surveyor_waypoints_T1_spaced.csv` in the Surveyor workspace and set the
recovery point before starting. CSV does not include recovery or thrust settings.

This route retains original T1 points 1, 6, 11, 16, and 21 from
`~/Downloads/surveyor_waypoints_T1.csv`. It preserves both endpoints.
Leg lengths are 9.23, 8.46, 8.82, and 8.53 metres. The original route has
1.65–2.17 metre legs. The greatest deviation of an original point from the new
connecting segments is approximately 0.27 metres.

The November 16 session `20261116_201217_963152_971e28ff` reports successive
OIWPL targets while still several metres away, with repeated near-180-degree
guidance heading changes. Wider spacing is a mitigation for overlapping leg
transitions inferred from that recording. It is not a confirmed firmware fix;
the revised route still needs an observed boat run. The onboard DEBUG fields
and PSEAG code M remain undocumented here.
