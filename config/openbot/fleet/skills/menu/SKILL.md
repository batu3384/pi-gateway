---
name: menu
description: "Pi Gateway durum kartı. Kullanıcı /menu, menü veya panel durumu isteyince pi-gateway-ops status çalıştır; çıktıyı aynen yaz."
version: 2.0.0
author: Pi Gateway
license: MIT
platforms: [linux]
metadata:
  openbot:
    tags: [Pi-Gateway, OpenBot, Menu]
---
# Pi Gateway Durum Kartı

## When to Use

Kullanıcı şunlardan birini isterse:

- `/menu`, `menü`, `panel`, `durum kartı`

`/dns` `/ssd` `/backup` `/recover` icin ayri skill'ler var.

## Action

```bash
pi-gateway-ops status
```

Çıktıyı olduğu gibi sohbete yaz.
