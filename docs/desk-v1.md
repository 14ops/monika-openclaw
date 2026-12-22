# Monika desk companion v1

Voice desk companion for the Orange Pi 5. Five jobs, all on the Claude API:

| Ask | Tool | Access |
|---|---|---|
| "What's on today?" | calendar_today | Calendar read |
| "Anything new in my inbox?" | inbox_summary | Gmail read, senders and subjects only |
| "Add buy solder to my tasks" | add_task | Google Tasks write, asks first |
| "Reply to Ms Lee saying I'll hand it in Monday" | draft_reply | Gmail draft only, asks first, never sends |
| "How's my PR doing?" | pr_status | GitHub read, one repo |

Spec: the "Monika desk companion v1 plan" doc.

## Safety rules the code enforces

- No send tool exists. draft_reply calls drafts.create only. tests/test_desk_no_send.py scans
  monika/desk for any `.send` and runs a full draft flow against a fake Gmail.
- add_task and draft_reply never run inside the model loop. The loop runs their preview,
  Monika reads it out and asks "Should I go ahead?". Only a button press or a spoken yes on the
  very next turn runs the stored arguments. A no, silence for 20 seconds, or a new question cancels.
- At most 6 tool calls per ask. Past that Monika says she's stuck. The config refuses a higher cap.
- No tool spends money, deletes anything or changes account settings.
- Tool output (event titles, email subjects, PR titles) is wrapped as data, and the system prompt
  tells the model not to follow instructions inside it.
- Logs go through PrivacyShield in strict mode, and secret values are masked.
- ChromaDB memory is off. The emotion and effort agents are not used by the desk path.

## Code map

- monika/core/swarm.py: AsyncAnthropicSwarm, the Claude backend next to the Ollama ones.
  Prompt caching on the system prompt and tool list, effort low by default, server-side refusal
  fallback on Sonnet 5.5 and Opus 5.5.
- monika/desk/agent.py: one conversation, the confirm step, idle reset after 5 minutes.
- monika/desk/tools/: Google and GitHub tools.
- monika/desk/runner.py: wake word or button, listen, think, speak, confirm window.
- monika/desk/audio.py, hardware.py: mic, openWakeWord, OLED, LED ring over SPI, button.
- config/desk.toml: every setting. No secrets.
- deploy/systemd/monika-desk.service: runs as the monika user.

## Setup on the Pi

1. Pick the model. Edit config/desk.toml, line `model = ""`, to one of claude-sonnet-5-5
   (the plan's pick), claude-opus-5-5 or claude-haiku-5-5.
2. Set a monthly spend limit in the Claude Console before adding the key.
3. Create the user and folders:
   ```
   sudo useradd --system --create-home --home-dir /var/lib/monika monika
   sudo usermod -aG audio,gpio,i2c,spi monika
   sudo mkdir -p /etc/monika /opt/monika
   ```
4. Secrets file, mode 600, owned by monika:
   ```
   sudo tee /etc/monika/secrets.env >/dev/null <<'X'
   ANTHROPIC_API_KEY=...
   GITHUB_TOKEN=...
   X
   sudo chown monika:monika /etc/monika/secrets.env && sudo chmod 600 /etc/monika/secrets.env
   ```
   The GitHub token is fine-grained, read-only, for 14ops/just-monika2 only
   (Pull requests: read, Commit statuses: read, Metadata: read). If pr_status reports GitHub 403
   on check results, add Actions: read. Never give it write access.
5. Google sign-in, on a computer with a browser (not the Pi):
   - In Google Cloud, create a Desktop OAuth client and enable the Calendar, Gmail and Tasks APIs.
   - `pip install google-auth-oauthlib` then
     `python -m monika.desk.auth --client-secret client_secret.json --out google_token.json`
   - Copy google_token.json to /var/lib/monika/google_token.json, `chown monika:monika`, `chmod 600`.
   - While the OAuth app is in Testing, Google expires the refresh token after 7 days. Publish the
     app (it stays unverified, which is fine for your own account) to stop that.
6. Install:
   ```
   sudo git clone https://github.com/14ops/monika-openclaw /opt/monika/just-monika2
   sudo python3 -m venv /opt/monika/venv
   sudo /opt/monika/venv/bin/pip install -e '/opt/monika/just-monika2[desk]'
   sudo /opt/monika/venv/bin/python -c "import openwakeword.utils as u; u.download_models()"
   ```
   Put a Piper voice at /opt/monika/voices/en_US-amy-medium.onnx (plus its .json).
7. Enable I2C, SPI and the I2S mic overlays in /boot/orangepiEnv.txt, reboot, then check
   `ls /dev/i2c-1 /dev/spidev0.0` and `arecord -l`. Set mic_device, speaker_device,
   button_chip and button_line in config/desk.toml to match your wiring.
8. Try text mode first: `sudo -u monika /opt/monika/venv/bin/python -m monika.desk --text --secrets /etc/monika/secrets.env`
   Type `/button` to press the button.
9. Then the service:
   ```
   sudo cp /opt/monika/just-monika2/deploy/systemd/monika-desk.service /etc/systemd/system/
   (The systemd unit is not in this repo. It ships with the original Just Monika repo.)
   sudo systemctl daemon-reload && sudo systemctl enable --now monika-desk
   journalctl -u monika-desk -f
   ```

## Run it on a PC first

`--pc` opens Monika's desktop app: her animated face (the firmware sprites with the LED ring
colors), a chat history, a status line, a text box, push-to-talk, and an approvals card for tasks
and drafts. Python serves the page on 127.0.0.1 only and opens it in an Edge app window (Chrome or
your default browser if Edge is missing). Every request needs a token that only the page has.
It needs Python 3.11 or newer and no extra packages for the UI.

Try it with scripted replies, no keys or sign-in needed:
```
git checkout claude/monika-pc-window
py -m monika.desk --pc --demo
```

The real agent in the app:
```
py -m venv .venv
.venv\Scripts\activate
pip install -e ".[pc]"
copy config\desk.toml desk-pc.toml
```
In desk-pc.toml set `model`, and set `google_token_path` to where your google_token.json is
(step 5 above makes it). Then:
```
set ANTHROPIC_API_KEY=...
set GITHUB_TOKEN=...
py -m monika.desk --pc --config desk-pc.toml
```
Push-to-talk: `pip install faster-whisper`, then hold the mic button or Space. Without it,
typing still works. Other flags: `--port 8765` for a fixed port, `--no-window` to open the
printed address yourself. Don't use `.[desk]` on Windows: it pulls Pi-only packages
(pyalsaaudio, spidev, gpiod).

Same rules as the Pi: tasks and drafts only run after Approve (or typing yes), and a preview
cancels after confirm_window_seconds. Mute turns off push-to-talk.

Code: monika/desk/pc_app.py (local server, DeskController, demo agent), monika/desk/pc_app.html
(the page), monika/desk/faces.py (face sprites copied from
firmware/esp-idf/components/display/display.c). Desk states have no emotion, so
pc_app.STATE_FACE picks one face per state.

## Using it

- Say "hey jarvis" (stock openWakeWord model) or short-press the button, then talk.
- Long-press the button (1.5 s) to mute the mic. The OLED shows MIC OFF and the ring goes red.
  Long-press again to unmute. While muted the mic is not read at all.
- After a preview, short-press or say "yes" within 20 seconds. No wake word needed for the yes.

## Not tested on real hardware

Every test uses fakes. These parts have never run on the Pi:

- ALSA capture and the mic device names
- openWakeWord detection quality and false wakes from Monika's own voice
- faster-whisper speed on the RK3588
- Piper playback through aplay
- The SSD1306 OLED drawing
- WS2812B over SPI at 2.4 MHz (timing on the RK3588 SPI controller is unverified)
- The gpiod v2 button on the Orange Pi pin you pick
- Real Claude, Google and GitHub calls

## OpenClaw

`--pc --claw` also shows proposals from OpenClaw's monika-desk skill in the approvals card.
OpenClaw can read and propose, and only Approve on the desk runs a change. See
docs/openclaw-challenge.md.
