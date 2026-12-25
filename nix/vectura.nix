# SPDX-License-Identifier: Apache-2.0
{
  lib,
  rustPlatform,
  stdenv,
  perl,
  cacert,
  src,
}:

rustPlatform.buildRustPackage (finalAttrs: {
  pname = "vectura";
  version = "0.3.0";
  inherit src;
  cargoHash = "sha256-sNW/fbIQKzDoyaNJctq7A8BJ02t/2hWsG4aVISX2z4w=";

  # Vectura uses both Rustls/AWS-LC and OpenSSL. Preserve the locked,
  # symbol-prefixed AWS-LC and upstream's no-dso OpenSSL build. The latter
  # prevents loading arbitrary engines or providers via OpenSSL config.
  nativeBuildInputs = [ perl ];
  preBuild = ''
    export AWS_LC_SYS_USE_SYSTEM=0 OPENSSL_NO_VENDOR=0
    export RUSTFLAGS="$RUSTFLAGS --remap-path-prefix=$NIX_BUILD_TOP=/build"
    export NIX_CFLAGS_COMPILE="$NIX_CFLAGS_COMPILE -ffile-prefix-map=$NIX_BUILD_TOP=/build"
  '';
  disallowedRequisites = [ stdenv.cc ];

  # The upstream bundled_binary test executes ./vectura. Run it against
  # our freshly compiled executable, never the committed Linux binary.
  postPatch = ''
    rm vectura

    # As in nixpkgs' static OpenSSL package, keep the temporary build
    # directory out of the compiled library's reported paths.
    substituteInPlace "$cargoDepsCopy"/source-registry-*/openssl-src-*/openssl/Configurations/unix-Makefile.tmpl \
      --replace-fail 'ENGINESDIR=$(libdir)' 'ENGINESDIR=$(OPENSSLDIR)' \
      --replace-fail 'MODULESDIR=$(libdir)' 'MODULESDIR=$(OPENSSLDIR)'

    # Avoid retaining the full compiler closure via OpenSSL_version().
    substituteInPlace "$cargoDepsCopy"/source-registry-*/openssl-src-*/openssl/crypto/build.info \
      --replace-fail 'mkbuildinf.pl "$(CC) ' 'mkbuildinf.pl "cc '
  '';

  # The local TLS tests load system roots to reject a self-signed server.
  # The sandbox otherwise supplies a deliberately absent certificate file.
  nativeCheckInputs = [ cacert ];
  preCheck = ''
    grep -E 'define +OPENSSL_NO_DSO\b' \
      target/*/release/build/openssl-sys-*/out/openssl-build/install/include/openssl/configuration.h
    ln -s "target/${stdenv.hostPlatform.rust.cargoShortTarget}/release/vectura" vectura
  '';

  doInstallCheck = true;
  installCheckPhase = ''
    runHook preInstallCheck
    test "$("$out/bin/vectura" --version)" = "vectura ${finalAttrs.version}"
    "$out/bin/vectura" serve --help > /dev/null
    patchelf --print-needed "$out/bin/vectura" > needed
    if grep -E '^lib(ssl|crypto)\.' needed; then
      echo "Vectura unexpectedly links a shared TLS library" >&2
      exit 1
    fi
    runHook postInstallCheck
  '';

  meta = {
    description = "Read VMware virtual disks over NFC for Xen Orchestra";
    homepage = "https://github.com/vatesfr/xen-orchestra/tree/master/@xen-orchestra/vmware-explorer/vectura";
    license = lib.licenses.agpl3Plus;
    mainProgram = "vectura";
    platforms = [ "x86_64-linux" ];
  };
})
