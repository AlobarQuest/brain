Shows a brain's admin screen on a page. The source is `docs/operations/pmo/admin-screen-library.md` in AlobarQuest/brain. After a change there, copy it here, and run `System: Reload`.

```space-lua
brains = brains or {}

--- The admin screen at a tailnet port, with a link that opens it in its own tab.
function brains.adminScreen(name, port)
  local address = "https://ovh-vps1.tail70f862.ts.net:" .. port .. "/pending"
  return widget.htmlBlock(dom.div {
    dom.p {
      dom.a { href = address, target = "_blank", rel = "noopener", "Open " .. name .. " in its own tab" },
      ". If the space below stays empty, connect this device to the tailnet, and allow local network access if the browser asks."
    },
    dom.iframe {
      src = address,
      title = name .. " admin screen",
      allow = "local-network-access; local-network",
      style = "box-sizing:border-box; width:100%; height:80vh; border:1px solid #8888; border-radius:6px;"
    }
  })
end
```
