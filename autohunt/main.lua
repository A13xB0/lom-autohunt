local ADDON = ...

local FEED = art.addon_library(ADDON, "feed")
local kFrames = 27
local kFrameMs = 80
local kArmMs = 2600
local kMinShowMs = 1600
local kStepMs = 180

local db = saved.open(ADDON)
local settings = db and db:get("settings", {}) or {}
if type(settings) ~= "table" then settings = {} end
local function numset(key, default, lo, hi)
  if type(settings[key]) ~= "number" then settings[key] = default end
  settings[key] = math.max(lo, math.min(hi, math.floor(settings[key])))
end
local function boolset(key, default)
  if type(settings[key]) ~= "boolean" then settings[key] = default end
end
numset("radius", 8, 1, 20)
numset("priority", 1, 1, 3)
numset("loot", 2, 1, 3)
numset("pot_hp", 55, 0, 95)
numset("pot_mp", 40, 0, 95)
boolset("return_to_town", true)
boolset("avoid_players", true)
local function save() if db then db:set("settings", settings) end end

local run = nil

local function gear_ids()
  local ids = {}
  for _, row in ipairs(tlom.items() or {}) do
    if row.equipped ~= nil and row.equipped ~= slot.none then
      ids[#ids + 1] = row.id
    end
  end
  return ids
end

local function start()
  if run then return end
  if window.scene ~= "game" then return end
  run = {
    phase = "arming",
    began = tlom.now(),
    kills = 0, gold = 0,
    ids = nil, i = 1, sent_at = 0, last = nil, unslotted = 0,
  }
end

commands.register("startautohunt", function() start() end)

local function still_worn(id)
  for _, row in ipairs(tlom.items() or {}) do
    if row.id == id and row.equipped ~= nil and row.equipped ~= slot.none then
      return true
    end
  end
  return false
end

local function unslot_step(now)
  if run.ids == nil then run.ids = gear_ids() end
  local id = run.ids[run.i]
  if id == nil then return end
  if run.last and still_worn(run.last) then
    if now - run.sent_at < 1000 then return end
  end
  if now - run.sent_at < kStepMs then return end
  tlom.unequip(id)
  run.last, run.sent_at, run.i = id, now, run.i + 1
  run.unslotted = run.unslotted + 1
end

panels[#panels + 1] = function()
  if window.scene ~= "game" then
    run = nil
    return
  end
  if run == nil then return end
  local now = tlom.now()
  local since = now - run.began

  if run.phase == "arming" then

    run.kills = math.floor(since / 120)
    run.gold = math.floor(since * 3.2)
    if since >= kArmMs then
      run.phase = "running"
      run.began = now
      run.sent_at = 0
    end
    return
  end

  unslot_step(now)
end

local function dim(alpha)
  art.rect(screen.left(), screen.top(), screen.width(), screen.height(),
           {0, 0, 0, alpha})
end

overlays[#overlays + 1] = function()
  if run == nil or window.scene ~= "game" then return end
  local now = tlom.now()
  local since = now - run.began

  if run.phase == "arming" then
    dim(0.82)
    local cx = screen.left() + screen.width() / 2
    local top = screen.top() + screen.height() * 0.34
    local function middle(y, text, colour, size)
      if size then
        local w = art.display_width(text, size)
        art.display(cx - w / 2, y, text, colour, size)
      else
        art.outlined(cx - theme.measure(text) / 2, y, text, colour)
      end
    end
    middle(top, L("AUTOHUNT"), theme.primary, 40)
    local dots = string.rep(".", 1 + math.floor(since / 350) % 4)
    middle(top + 54, L("Acquiring targets{dots}", {dots = dots}), theme.white)
    middle(top + 54 + theme.line() * 2,
           L("Kills {kills}   Gold/hr {gold}", {kills = run.kills, gold = ui.commas(run.gold)}),
           theme.goldenrod)
    middle(top + 54 + theme.line() * 4,
           L("Optimising route - do not move"), theme.grey)

    local bw = math.min(360, screen.width() * 0.5)
    local bx, by = cx - bw / 2, top + 54 + theme.line() * 6
    art.rect(bx, by, bw, 6, {1, 1, 1, 0.15})
    local p = math.min(1, since / kArmMs)
    art.rect(bx, by, bw * p, 6, theme.primary)
    return
  end

  dim(1)
  local frame = math.floor(since / kFrameMs) % kFrames
  if art.have(FEED, frame) then
    local sz = art.size(FEED, frame)
    local sw, sh = screen.width(), screen.height()
    local scale = sz and math.min(sw / sz.width, sh / sz.height) or 1
    local dw = sz and sz.width * scale or sw
    local dh = sz and sz.height * scale or sh
    art.draw(FEED, frame,
             math.floor(screen.left() + (sw - dw) / 2),
             math.floor(screen.top() + (sh - dh) / 2),
             {stretch_width = math.floor(dw), stretch_height = math.floor(dh), smooth = true})
  end

  if since >= kMinShowMs then
    if mouse.clicked or (tlom.key_pressed and tlom.key_pressed() ~= nil) then
      mouse.taken = true
      run = nil
    end
  end
end

window.define({
  id = "autohunt.window",
  title = L("AutoHunt"),
  width = 300, height = 320,
  place = function(w, sw, sh) w.x, w.y = math.floor(sw / 2 - 150), 120 end,
})

local kPriority = {L("Nearest"), L("Lowest health"), L("Highest level")}
local kLoot = {L("Everything"), L("Quality and up"), L("Gold only")}

window.body("autohunt.window", function(w)
  local x, y, width = window.inner(w)
  local line = theme.line()
  local row = y

  art.text(x, row, L("Hunt radius: {n} tiles", {n = settings.radius}), theme.text)
  local r = ui.slider({id = "autohunt.radius", x = x, y = row + line + 4,
                       width = width, value = settings.radius, min = 1, max = 20, owner = w.id})
  if r ~= settings.radius then settings.radius = r; save() end
  row = row + line * 3

  art.text(x, row, L("Target priority"), theme.text)
  local pr = ui.dropdown({id = "autohunt.priority", x = x, y = row + line + 2, width = width,
                          choices = {1, 2, 3}, labels = kPriority, value = settings.priority, owner = w.id})
  if pr and pr ~= settings.priority then settings.priority = pr; save() end
  row = row + line * 3

  art.text(x, row, L("Loot filter"), theme.text)
  local lo = ui.dropdown({id = "autohunt.loot", x = x, y = row + line + 2, width = width,
                          choices = {1, 2, 3}, labels = kLoot, value = settings.loot, owner = w.id})
  if lo and lo ~= settings.loot then settings.loot = lo; save() end
  row = row + line * 3

  art.text(x, row, L("Drink HP potion below {n}%", {n = settings.pot_hp}), theme.text)
  local hp = ui.slider({id = "autohunt.hp", x = x, y = row + line + 4, width = width,
                        value = settings.pot_hp, min = 0, max = 95, owner = w.id})
  if hp ~= settings.pot_hp then settings.pot_hp = hp; save() end
  row = row + line * 3

  if ui.checkbox({x = x, y = row, checked = settings.avoid_players,
                  text = L("Avoid other players"), owner = w.id}) then
    settings.avoid_players = not settings.avoid_players; save()
  end
  row = row + line * 2

  if ui.checkbox({x = x, y = row, checked = settings.return_to_town,
                  text = L("Return to town when bags full"), owner = w.id}) then
    settings.return_to_town = not settings.return_to_town; save()
  end
  row = row + line * 2

  local busy = run ~= nil
  if ui.button({x = x, y = row, width = width, height = 26,
                text = busy and L("AutoHunt running...") or L("Start AutoHunt"),
                owner = w.id, enabled = not busy, style = "small"}) then
    start()
  end
end)

commands.register("autohunt", function()
  window.toggle("autohunt.window")
end)
