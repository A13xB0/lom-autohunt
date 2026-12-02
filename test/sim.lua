-- AutoHunt against stand-ins for the game.
-- lua5.4 test/sim.lua autohunt
local dir = arg[1]

slot = {none = 0, weapon = 1, armour = 2, helmet = 3, ring_l = 4, ring_r = 5}
local rows = {
  {id = 1, item = "sword", name = "Sword", equipped = slot.weapon},
  {id = 2, item = "mail", name = "Mail", equipped = slot.armour},
  {id = 3, item = "cap", name = "Cap", equipped = slot.helmet},
  {id = 4, item = "ring", name = "Ring", equipped = slot.ring_l},
  {id = 5, item = "potion", name = "Potion", equipped = slot.none},   -- in the bag
}

local NOW = 1000
local key_down = nil
local click = false

tlom = {
  now = function() return NOW end,
  items = function() return rows end,
  unequip = function(id)
    for _, r in ipairs(rows) do if r.id == id then r.equipped = slot.none end end
  end,
  key_pressed = function() return key_down end,
  log = print, notice = print,
}
local cmds = {}
commands = {register = function(name, fn) cmds[name] = fn; return true end}
saved = {open = function() return {get = function(_, _, d) return d end, set = function() end} end}
window = {scene = "game", define = function() end, body = function() end,
          inner = function() return 0, 0, 280, 300 end, toggle = function() end}
panels, overlays = {}, {}
local draws = {}
art = {
  addon_library = function() return "feed" end,
  have = function(_, i) return i >= 0 and i < 27 end,
  size = function() return {width = 306, height = 254, ready = true} end,
  draw = function(_, i) draws[#draws + 1] = i end,
  rect = function() end, text = function() end, outlined = function() end,
  display = function() end, display_width = function(s) return #s * 10 end,
}
theme = {line = function() return 14 end, measure = function(s) return #s * 6 end,
         primary = 1, white = 2, grey = 3, text = 4, goldenrod = 5}
ui = {slider = function(d) return d.value end, dropdown = function(d) return d.value end,
      checkbox = function() return false end, button = function() return false end,
      commas = function(n) return tostring(n) end}
screen = {left = function() return 0 end, top = function() return 0 end,
          width = function() return 1920 end, height = function() return 1080 end}
mouse = {clicked = false, taken = false}
L = function(s, t) return (s:gsub("{(%w+)}", function(k) return tostring((t or {})[k]) end)) end

assert(loadfile(dir .. "/main.lua"))("autohunt")

local function frame() for _, p in ipairs(panels) do p() end
                       for _, o in ipairs(overlays) do o() end end

local function worn()
  local n = 0
  for _, r in ipairs(rows) do if r.equipped ~= slot.none then n = n + 1 end end
  return n
end

print("worn at start:", worn())          -- 4
cmds.startautohunt("")

-- arming: nothing should come off yet
NOW = NOW + 1000; frame()
print("worn after 1s (arming):", worn())  -- still 4

-- past the arming screen, then let the paced unslotting run
NOW = NOW + 2000; frame()
for _ = 1, 60 do NOW = NOW + 200; frame() end
print("worn after running:", worn())      -- 0
print("feed frames drawn:", #draws > 0)

-- a click dismisses it
NOW = NOW + 200; mouse.clicked = true; frame()
print("run cleared on click:", overlays[1] and "overlay ok" or "?")
mouse.clicked = false
NOW = NOW + 200; frame()

-- the bag potion was never touched
local potion_ok = rows[5].equipped == slot.none and rows[5].id == 5
print("bag item untouched:", potion_ok)
print("OK")
