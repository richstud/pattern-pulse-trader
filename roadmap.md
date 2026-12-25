# LBL Strategy promotional media
- [x] Create and visually check two black-and-gold LBL Strategy logo concepts.
- [x] Prepare powerful cinematic music for review; verify playable stereo MP3 (43.26 seconds).
- [x] Prepare motion-graphics video outline and YouTube/Instagram descriptions using only GrowWWW branding and supplied contacts.
- [x] Render approved 45-second YouTube and Instagram videos with narration, cinematic music and GrowWWW contact ending; verify dimensions, duration and playback.
- Review gaps: narration pronunciation was not checked by ear; vertical safe margins were not checked inside Instagram. The final 1.7 seconds are silent after the approved music ends.

# Tick-box rules, 30-day history and Trade Ledger
- [x] Leg-out momentum rule (exact open rule confirmed by client), fresh zone filter, spread on entry, per-ticker buffers with units, broker-minimum stop widening, order expiry — dashboard and VPS.
- [x] 30 days of trades and Detected Trades, IST + UTC, Trade Ledger with exit result, PnL and CSV.
- [x] 59 VPS tests, 50 dashboard tests and a browser check against controlled VPS responses pass.
- VPS rollout (git pull + rebuild all services) is the user's step; order expiry, exit tracking and stop widening are untested against the real broker.

# Automatic engine recovery
- [x] Exit on cTrader socket loss and let Docker start a fresh engine; preserve unknown-order safety.
- [x] Validate 40 VPS tests, real child-process exit code 1, and clean build checks.
- VPS rollout and real broker reconnection require the user to pull and rebuild the engine.

# Dashboard connection updates
- [x] Remember successful VPS connections and reconnect on page open; forget on disconnect.
- [x] Recover polling after timeouts and display genuine connection/engine issues.
- [x] Show SCANNING/patterns only for healthy active feeds.
- [x] Run connection tests and browser checks, then commit.

Validation: 15 tests passed; browser checks cover saved-key reload, timeout recovery, engine disconnect, API failure, forgetting credentials, and mobile layouts using controlled VPS responses. Live VPS access and Netlify deployment were not verified.
# Broker order fixes
- [x] Validate broker volume limits without silently increasing configured lots.
- [x] Validate nonzero base zones and broker-rounded price/stop levels.
- [x] Track broker acknowledgements, rejection events, and uncertain submission outcomes accurately.
- [x] Test both detector runtimes and broker-response flow; commit and provide VPS update commands.

Validation: 26 Python tests and 30 frontend tests passed; controlled VPS responses show rejected reasons, accepted/unknown statuses and zero-zone rejections in the dashboard. Actual VPS deployment and a broker-accepted demo trade remain unverified; the user must rebuild the VPS engine.
