# FLUX on a Mac (optional, native, not Docker)

Recipe pictures are optional. `imagegen` makes them with FLUX, but FLUX needs a
GPU, and Docker on macOS gets no Metal. So a Mac runs
[mlx-openai-server](https://github.com/cubist38/mlx-openai-server) (an
OpenAI-compatible server over [mflux](https://github.com/filipstrand/mflux))
as a LaunchAgent, and `imagegen` calls its `/v1/images/generations`. Nothing
custom runs on the Mac. Any other server with the same OpenAI images API
(returning `b64_json`) should work too.

- **FLUX.1-schnell 4-bit** (`flux.yaml`): about 18 s a picture and 19 GB while
  drawing on an M5 Max 36 GB, unloaded after 60 s idle. Plan on 32 GB or more.
  FLUX.2 klein 4B (commented out) needs about half.
- **FLUX.1-schnell is gated on Hugging Face:** accept its license on the model
  page and run `hf auth login` once before the first download (~33 GB).
- **A laptop sleeps.** That's fine: the fill job retries every 30 min, and
  `/health` only says `"flux": true` while the Mac answers.
- **Keep the address fixed.** Give the Mac a DHCP reservation and use that IP
  in `FLUX_URL`. If your Docker host is on another VLAN, allow it to reach the
  Mac on TCP 8000.

## Install (once)

```sh
# 1. The server (needs Python 3.11 or 3.12; uv picks one).
uv tool install --python 3.12 mlx-openai-server
mkdir -p ~/mlx-flux && cp flux.yaml ~/mlx-flux/
#    MLX 0.31.2+ broke image generation with "There is no Stream(gpu, 0) in
#    current thread" (mlx-openai-server issue 314). If you hit it, pin 0.31.1
#    inside the tool's environment, and redo this after every upgrade:
uv pip install --python ~/.local/share/uv/tools/mlx-openai-server/bin/python mlx==0.31.1

# 2. Try it in the foreground (macOS asks once to accept incoming connections: Allow)
mlx-openai-server launch --config ~/mlx-flux/flux.yaml
#    from the Docker host: curl -s http://<Mac IP>:8000/v1/models

# 3. Run it at login
sed "s/YOUR_USER/$(whoami)/g" mlx-flux.plist > ~/Library/LaunchAgents/local.mealie-sidecar.mlx-flux.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.mealie-sidecar.mlx-flux.plist
tail -f ~/Library/Logs/mlx-flux.log
```

`HF_HUB_OFFLINE=1` in the plist stops the server from checking Hugging Face at
every start; remove it for the first run if the weights aren't downloaded yet.

Test a picture:

```sh
curl -s http://localhost:8000/v1/images/generations -H 'Content-Type: application/json' \
  -d '{"model":"flux-schnell","prompt":"a bowl of chicken soup","size":"1024x1024","steps":4}' \
  | python3 -c 'import sys,json,base64; open("/tmp/t.png","wb").write(base64.b64decode(json.load(sys.stdin)["data"][0]["b64_json"]))'
open /tmp/t.png
```

Then set `FLUX_URL=http://<Mac IP>:8000` in `.env` and `docker compose up -d`.
To stop: `launchctl bootout gui/$(id -u)/local.mealie-sidecar.mlx-flux`.
