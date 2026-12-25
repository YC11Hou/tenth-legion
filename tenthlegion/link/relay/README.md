# The relay

A small Cloudflare Worker that passes sealed messages between the phone app and your Mac, at home and outside; the app needs one. It sees ciphertext only: the keys are exchanged when a device is paired and never reach it. The free plan is enough for one household.

## 1. Deploy your own

```sh
cd tenthlegion/link/relay
npm install
npx wrangler login      # opens Cloudflare in your browser
npx wrangler deploy     # prints an address like https://tenthlegion-relay.<account>.workers.dev
```

## 2. Connect the Mac

1. Give setup the address with `wss://` in front: `./tenthlegionctl setup set link.relay wss://tenthlegion-relay.<account>.workers.dev`.
2. Start the connector: `./tenthlegionctl link start`.
3. Pair a phone: `./tenthlegionctl link pair` shows a QR code; compare the four digits on both screens, then approve.
4. `./tenthlegionctl link devices` lists the paired devices; `./tenthlegionctl link revoke <device>` removes one.

The sealing is in `tenthlegion/link/crypto.py`, with test vectors in `tenthlegion/link/vectors.json`.
