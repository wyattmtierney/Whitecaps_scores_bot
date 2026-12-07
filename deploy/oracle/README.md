# Running the bot on Oracle Cloud Always Free

This moves the bot off Railway's shared, rotating outbound IPs onto a free VM
with a **reserved public IP** that never changes and isn't shared. It's aimed at
API-Football suspensions and ESPN 403s.

## 1. Sign up

- Go to oracle.com/cloud/free and create a Free Tier account.
- Oracle asks for a card to verify you. Stay on **Always Free** and don't
  upgrade to Pay As You Go; on Always Free you can't be charged.
- Pick your **home region** carefully, because it can't be changed later and
  Always Free resources only live there. San Jose (US West) or Toronto are both fine.

## 2. Create the VM

Go to Compute → Instances → **Create instance**:

| Setting | Value |
|---|---|
| Image | Canonical **Ubuntu 24.04** |
| Shape | **VM.Standard.E2.1.Micro** (Always Free). If you can get it, Ampere **A1.Flex** with 1 OCPU / 6 GB is roomier. |
| Networking | Create a new VCN with a public subnet, and assign a public IPv4 address |
| SSH keys | "Generate a key pair for me" → **download the private key** |
| Advanced options → Management → Initialization script | Paste the whole of `cloud-init.yaml` |

Click Create. Setup runs for a few minutes after the VM boots.

## 3. Make the IP permanent

On the instance, go to Attached VNICs → the VNIC → IPv4 Addresses → ⋯ → **Edit**.
Choose **Reserved public IP**, then create a new one. This IP is now fixed even
if the VM is rebuilt.

## 4. Add the secrets

```sh
ssh -i <downloaded-key> ubuntu@<reserved-ip>
sudo nano /etc/whitecaps-bot.env
```

Copy `DISCORD_TOKEN`, `CHANNEL_ID`, `FORUM_CHANNEL_ID` and `API_FOOTBALL_KEY`
from Railway's Variables tab.

## 5. Cut over

**Only one copy of the bot should run at a time**, or every post appears twice.

1. In Railway, remove the active deployment of `Whitecaps_scores_bot`. Keep the
   service, so you can switch back.
2. On the VM, start the bot and watch the startup log:

```sh
sudo systemctl enable --now whitecaps-bot
journalctl -u whitecaps-bot -f
```

3. Run `/preview` in bot-test.

To go back to Railway: `sudo systemctl disable --now whitecaps-bot`, then redeploy on Railway.

## Updates

A timer checks GitHub every 5 minutes. When something new is on `main`, it pulls,
installs requirements and restarts the bot, just like Railway's auto-deploy.

- Deploy log: `journalctl -u whitecaps-update`
- Bot log: `journalctl -u whitecaps-bot`

## Good to know

- Oracle can reclaim Always Free VMs that sit nearly idle for a long stretch. A
  bot polling every 30 seconds usually isn't idle enough to be reclaimed, but
  if the VM ever disappears, recreate it with this same file. The reserved IP
  survives.
- Registering the reserved IP with API-Sports isn't required. If support asks
  where requests come from, give them this IP.
