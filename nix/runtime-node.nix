{
  lib,
  pkgs,
  openssl_3_5,
}:
let
  lts = builtins.fromJSON (builtins.readFile ./sources/node-lts.json);
  major = toString lts.major;
  buildNode = pkgs."nodejs_${major}";
  nodejs = pkgs."nodejs-slim_${major}";
in
assert lib.assertMsg (
  builtins.isInt lts.major && builtins.match "[A-Za-z]+" lts.codename != null
) "Invalid Node.js LTS selection";
assert lib.assertMsg (
  lib.versions.major buildNode.version == major && buildNode.version == nodejs.version
) "Node.js build and runtime versions must match the selected LTS line";
assert lib.versionAtLeast openssl_3_5.version "3.5.9";
{
  inherit buildNode nodejs;
  inherit (lts) codename;
  # Verify both the reported OpenSSL version and the mapped libraries at install time.
  openssl = openssl_3_5;
}
