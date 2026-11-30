-- mode8_sprite.lua: play Mode 8 sprite exports in LOVE 11.x (MIT license, see LICENSE).
--
--   local Mode8 = require("mode8_sprite")
--   local hero = Mode8.load("art/hero/hero.lua")   -- the export's description; the atlas loads beside it
--   local actor = hero:newActor()                  -- plays "idle" (else the first animation)
--   function love.update(dt) actor:update(dt) end
--   function love.draw() actor:draw(160, 120, 4) end   -- (160, 120) is where the feet stand, 4x zoom
--
--   actor:play("walk")          -- switch (no restart when it is already playing; pass true to restart)
--   actor.flip = true           -- face left: the sprite mirrors around its feet
--   actor.finished              -- true once a one-shot animation (loop = false) shows its last frame
--
-- The atlas is drawn with nearest filtering at whole-pixel positions, so pixel art stays crisp at any
-- integer zoom. Per-frame holds (`durations`, in steps of the animation's fps) are honored.

local Mode8 = {}

local Sheet = {}
Sheet.__index = Sheet

local Actor = {}
Actor.__index = Actor

local function dirname(path)
  return path:match("^(.*[/\\])") or ""
end

--- Load a Mode 8 LOVE export: `path` is the `<name>.lua` description written by `mode8 export
--- --formats love2d`; its atlas image is read from the same folder.
function Mode8.load(path)
  local chunk = assert(love.filesystem.load(path))
  local desc = chunk()
  local image = love.graphics.newImage(dirname(path) .. desc.image)
  image:setFilter("nearest", "nearest")
  local quads = {}
  for name, r in pairs(desc.frames) do
    quads[name] = love.graphics.newQuad(r.x, r.y, r.w, r.h, desc.width, desc.height)
  end
  return setmetatable({
    desc = desc,
    image = image,
    quads = quads,
    frames = desc.frames,
    pivot = desc.pivot,
    animations = desc.animations,
  }, Sheet)
end

--- The animation names of the sheet, sorted.
function Sheet:animationNames()
  local names = {}
  for name in pairs(self.animations) do
    names[#names + 1] = name
  end
  table.sort(names)
  return names
end

--- A new player of this sheet, starting `animation` (default "idle", else the first by name).
function Sheet:newActor(animation)
  return Actor.new(self, animation)
end

--- Draw one frame of the sheet with its feet at (x, y).
function Sheet:drawFrame(frame, x, y, scale, flip)
  scale = scale or 1
  local sx = flip and -scale or scale
  love.graphics.draw(self.image, self.quads[frame], math.floor(x + 0.5), math.floor(y + 0.5), 0, sx, scale,
    self.pivot.x, self.pivot.y)
end

local function holdTime(anim, index)
  local ticks = (anim.durations and anim.durations[index]) or 1
  return ticks / anim.fps
end

function Actor.new(sheet, animation)
  local self = setmetatable({sheet = sheet, flip = false, time = 0, index = 1, finished = false}, Actor)
  if animation == nil then
    if sheet.animations.idle then
      animation = "idle"
    else
      animation = sheet:animationNames()[1]
    end
  end
  self:play(animation, true)
  return self
end

--- Start animation `name`; when it is already playing nothing changes unless `restart` is true.
function Actor:play(name, restart)
  if self.name == name and not restart then
    return self
  end
  local anim = self.sheet.animations[name]
  assert(anim, "mode8_sprite: no animation named " .. tostring(name))
  self.name, self.anim = name, anim
  self.index, self.time, self.finished = 1, 0, false
  return self
end

--- Advance by `dt` seconds.
function Actor:update(dt)
  if self.finished then
    return
  end
  local anim = self.anim
  self.time = self.time + dt
  while self.time >= holdTime(anim, self.index) do
    self.time = self.time - holdTime(anim, self.index)
    if self.index < #anim.frames then
      self.index = self.index + 1
    elseif anim.loop then
      self.index = 1
    else
      self.finished, self.time = true, 0
      break
    end
  end
end

--- The name of the frame showing now.
function Actor:frame()
  return self.anim.frames[self.index]
end

--- Draw the current frame with its feet at (x, y), `scale` times (default 1); `flip` (default
--- `self.flip`) mirrors it around the feet.
function Actor:draw(x, y, scale, flip)
  if flip == nil then
    flip = self.flip
  end
  self.sheet:drawFrame(self:frame(), x, y, scale, flip)
end

Mode8.Sheet = Sheet
Mode8.Actor = Actor
return Mode8
