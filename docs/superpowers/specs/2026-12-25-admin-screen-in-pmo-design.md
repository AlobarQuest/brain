# Admin screens in the PMO: design

Status: draft, waiting for Devon's approval.

## Intent

Devon wants to manage the brains from the PMO (SilverBullet, `https://work.alobar.net`), the one place where Devon
sees the state of the estate. The brains already have the controls, so the PMO shows them and adds none.

## Approaches

| Approach | Trade-off | Decision |
|---|---|---|
| Embed each admin screen in its PMO page | One set of screens. Works only on the tailnet | Picked by Devon, 2026-12-25 |
| Build lists, forms, and buttons in the PMO | Works anywhere, but it's a second set of screens, and anything that can edit PMO pages could change the brains | Rejected |

## Design

1. **Brains.** The admin app's `frame-ancestors` changes from `'none'` to `https://work.alobar.net`. No other site
   can embed the screens. The checks on `Host` and `Origin`, and the public app, don't change.
2. **VPS.** The PMO uses `https`, and browsers refuse an `http` page inside it. `tailscale serve` adds an `https`
   address for each brain on `ovh-vps1.tail70f862.ts.net`: App 8441, Infra 8442, Open 8443, Code 8444. The `http`
   addresses on 8101 to 8104 stay. Coolify doesn't change, and Funnel stays off.
3. **PMO.** A page `Library/Brains/Admin screen` defines one function, which returns an iframe with a title, most of the
   window's height, and permission to reach the local network. `Brains/App Brain` and the other three pages call it, and
   keep a link that opens the screen in its own tab. The `Brains` page stays a list, with its links moved to `https`.
   The function's source is in this repository, and a person or an agent copies it to the PMO, as localops does.

## What Devon sees

- Chrome asks once whether `work.alobar.net` can reach devices on the local network, because Chrome counts tailnet
  addresses as local. Whether Safari asks isn't documented, so the trial checks it.
- Off the tailnet, the frame stays empty. The text next to it says so.

## Order

1. Merge the brain change. All four brains redeploy, and each is offline for about 45 seconds.
2. Add the `https` address and the PMO page for App Brain only.
3. Devon tries it on the Mac and the iPhone.
4. Do the other three. If the frame doesn't work well on the phone, the link stays the way in there.

## Limits

- PMO pages and scripts can show a screen, but the browser stops them from reading it or pressing its buttons.
- A certificate's name is published in public certificate logs, so the VPS's tailnet name becomes public. The address
  still answers only on the tailnet.

## Not in this change

Counts of waiting proposals in the PMO, sign-in for the admin screens, and use from outside the tailnet.

## Tests

- The admin app sends the new `frame-ancestors` value, and the existing `Host` and `Origin` tests still pass.
- In a browser, from the PMO: the screen loads, a search works, and an edit and its restore work on a test record.
