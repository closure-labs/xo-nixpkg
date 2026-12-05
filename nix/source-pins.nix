{ lib }:

let
  pins = {
    xenOrchestra = builtins.fromJSON (builtins.readFile ./sources/xen-orchestra.json);
    libvhdi = builtins.fromJSON (builtins.readFile ./sources/libvhdi.json);
  };
  isHash = value: builtins.isString value && lib.hasPrefix "sha256-" value;
  xo = pins.xenOrchestra;
  vhdi = pins.libvhdi;
  isVersion = version: builtins.isString version && builtins.match "[0-9]+(\\.[0-9]+)+" version != null;
  normalizeVersion = version:
    let
      match = builtins.match "(.+[.][0-9]+)[.]0" version;
    in
    if match == null then version else normalizeVersion (builtins.head match);
  compareVersions = a: b: builtins.compareVersions (normalizeVersion a) (normalizeVersion b);
  inherit (xo.channels) latest stable;
  minimumSecureVersion = xo.minimumSecureVersion or "0.0";
  stableFallback = stable.fallbackToLatest or false;
  rollingVersion =
    channel: builtins.match "unstable-[0-9]{4}-[0-9]{2}-[0-9]{2}" channel.version != null;
  validXoPin =
    channel:
    builtins.match "[a-f0-9]{40}" channel.rev != null
    && isHash channel.yarnHash
    && isHash channel.docsYarnHash;
in
assert lib.assertMsg (
  xo.schemaVersion == 2
  && xo.owner == "vatesfr"
  && xo.repo == "xen-orchestra"
  && builtins.isList xo.excludedStableVersions
  && lib.all isVersion xo.excludedStableVersions
  && isVersion minimumSecureVersion
  && builtins.isAttrs xo.channels
  &&
    builtins.attrNames xo.channels == [
      "latest"
      "rolling"
      "stable"
    ]
  && isVersion latest.version
  && isVersion stable.version
  && builtins.isBool stableFallback
  && rollingVersion xo.channels.rolling
  && lib.all validXoPin (builtins.attrValues xo.channels)
) "invalid Xen Orchestra source-lock contract";
assert lib.assertMsg (
  lib.all (pin: compareVersions pin.version minimumSecureVersion >= 0) [ latest stable ]
) "Xen Orchestra official source pin is below the minimum secure version ${minimumSecureVersion}";
assert lib.assertMsg (
  lib.all (excluded: compareVersions stable.version excluded != 0) xo.excludedStableVersions
  && (
    if stableFallback then
      builtins.removeAttrs stable [ "fallbackToLatest" ] == latest
    else
      compareVersions latest.version stable.version > 0
  )
) "invalid Xen Orchestra stable pin or latest fallback";
assert lib.assertMsg (
  vhdi.schemaVersion == 1
  && vhdi.type == "Url"
  && vhdi.unpack == true
  && builtins.match "[0-9]{8}" vhdi.version != null
  && lib.hasSuffix "/libvhdi-alpha-${vhdi.version}.tar.gz" vhdi.url
  && isHash vhdi.hash
) "invalid libvhdi source-lock contract";
pins
