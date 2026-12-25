rec {
  description = "Xen Orchestra CE and libvhdi packages for NixOS";

  nixConfig = {
    # Flake configuration is security-sensitive and Nix requires these values
    # to be literal (imported or interpolated values are rejected as thunks).
    extra-substituters = [ "https://xen-orchestra-ce.cachix.org" ];
    extra-trusted-public-keys = [
      "xen-orchestra-ce.cachix.org-1:WAOajkFLXWTaFiwMbLidlGa5kWB7Icu29eJnYbeMG7E="
    ];
  };

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    libvhdi-nixpkg = {
      url = "tarball+https://github.com/closure-labs/libvhdi-nixpkg/archive/6a86e95bbde7fb10b7c1c37936f73cdca77d03467b762ccd8a317cc596704e2e.tar.gz";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    tack-source = {
      url = "github:manic-systems/tack/673997981720feebb3870645932b6cfe6657db9f";
      flake = false;
    };
    xo-latest = {
      url = "github:vatesfr/xen-orchestra/c694c3687f0d787e740239178a770eeb8ba351cc";
      flake = false;
    };
    xo-stable = {
      url = "github:vatesfr/xen-orchestra/77b00ff8710d7d8d50272398575020de786813cb";
      flake = false;
    };
    xo-rolling = {
      url = "github:vatesfr/xen-orchestra/abebeb4ff191b6507e7b52f5d1c74bdf6e200894";
      flake = false;
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      libvhdi-nixpkg,
      tack-source,
      xo-latest,
      xo-rolling,
      xo-stable,
      ...
    }:
    let
      supportedSystems = [
        "x86_64-linux"
      ];
      binaryCache = {
        name = "xen-orchestra-ce";
        url = builtins.head nixConfig.extra-substituters;
        publicKey = builtins.head nixConfig.extra-trusted-public-keys;
      };
      forAllSystems = nixpkgs.lib.genAttrs supportedSystems;
      ciLib = import ./nix/ci-plan.nix { lib = nixpkgs.lib; };
      classifierContract = builtins.fromJSON (builtins.readFile ./ci/classifier.json);
      sourcePins = import ./nix/source-pins.nix { lib = nixpkgs.lib; };
    in
    {
      lib = ciLib // {
        projectVersion = nixpkgs.lib.removeSuffix "\n" (builtins.readFile ./VERSION);
        inherit binaryCache sourcePins;
        ciClassifier = classifierContract;
        ciSecurityFixtures = forAllSystems (
          system:
          import ./nix/security-fixtures.nix {
            pkgs = nixpkgs.legacyPackages.${system};
            source = self;
          }
        );
        ciPlans = forAllSystems (system: {
          validation = ciLib.mkCiPlan {
            name = "xo-nixpkg-validation";
            targets = map (target: {
              inherit (target) name;
              attribute = builtins.replaceStrings [ "x86_64-linux" ] [ system ] target.attribute;
            }) classifierContract.validationTargets;
          };
          publish = ciLib.mkCiPlan {
            name = "xo-nixpkg-publish";
            targets = map (target: {
              inherit (target) name;
              attribute = builtins.replaceStrings [ "x86_64-linux" ] [ system ] target.attribute;
            }) classifierContract.publicationTargets;
          };
        });
      };

      packages = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          mkXo =
            channel: source:
            let
              pin = sourcePins.xenOrchestra.channels.${channel};
            in
            assert pkgs.lib.assertMsg (
              source.rev == pin.rev
            ) "XO ${channel} flake input disagrees with its source pin";
            pkgs.callPackage ./default.nix {
              # Upstream XO still uses fuse-native's FUSE 2 API. Keep the
              # compatibility leaf private; libvhdi and pkgs.fuse stay on v3.
              fuse2 = pkgs.callPackage ./nix/fuse2-compat { };
              inherit channel source;
              inherit (pin) docsYarnHash version yarnHash;
              sourceRev = pin.rev;
            };
          latest = mkXo "latest" xo-latest;
          stable = mkXo "stable" xo-stable;
          rolling = mkXo "rolling" xo-rolling;
          mkSupplyProtector =
            channel: package: source:
            pkgs.callPackage ./nix/supply-protector.nix {
              cachePublicKey = binaryCache.publicKey;
              cacheUrl = binaryCache.url;
              inherit channel package;
              inherit (sourcePins.xenOrchestra.channels.${channel}) version;
              sourceRev = source.rev;
              sourceTimestamp = source.lastModified;
            };
          latestSupplyProtector = mkSupplyProtector "latest" latest xo-latest;
          stableSupplyProtector = mkSupplyProtector "stable" stable xo-stable;
          rollingSupplyProtector = mkSupplyProtector "rolling" rolling xo-rolling;
          flakePlanRunner = pkgs.callPackage ./nix/flake-plan-runner.nix { };
          applications = import ./nix/applications.nix {
            inherit binaryCache pkgs;
            tack = pkgs.callPackage "${tack-source}/nix/package.nix" { };
            nixpkgsPath = nixpkgs.outPath;
            planRunner = flakePlanRunner;
          };
          automationRuntime = pkgs.symlinkJoin {
            name = "xo-nixpkg-automation-runtime-${self.lib.projectVersion}";
            paths = [ flakePlanRunner ] ++ builtins.attrValues applications;
            meta.description = "Packaged xo-nixpkg CI, publication, queue, and updater applications";
          };
        in
        {
          inherit latest rolling stable;
          devenv = pkgs.devenv;
          rolling-candidate = rolling;
          runtime-node = (pkgs.callPackage ./nix/runtime-node.nix { }).nodejs;
          supply-protector = latestSupplyProtector;
          supply-protector-latest = latestSupplyProtector;
          supply-protector-stable = stableSupplyProtector;
          supply-protector-rolling = rollingSupplyProtector;
          latest-upstream = rolling;
          xen-orchestra-ce = latest;
          xen-orchestra-ce-latest = latest;
          xen-orchestra-ce-stable = stable;
          xen-orchestra-ce-rolling = rolling;
          xen-orchestra-ce-latest-upstream = rolling;
          automation-runtime = automationRuntime;
          ci-admission = applications.ciAdmission;
          open-update-pr = applications.openUpdatePr;
          publication-plan = applications.publicationPlan;
          release-proposal = applications.releaseProposal;
          fetch-evidence = applications.fetchEvidence;
          publication-controller = applications.publicationController;
          security-applicability = applications.securityApplicability;
          security-scan = applications.securityScan;
          security-review-all = applications.securityReviewAll;
          inherit (libvhdi-nixpkg.packages.${system}) libvhdi;
          flake-plan-runner = flakePlanRunner;
          default = latest;
        }
      );

      devShells = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          developmentEnvironment = import ./nix/development-environment.nix { inherit pkgs; };
        in
        {
          default = pkgs.mkShellNoCC (
            developmentEnvironment.env
            // {
              packages = developmentEnvironment.packages ++ [ pkgs.devenv ];
            }
          );

          updater = pkgs.mkShellNoCC {
            packages = [
              pkgs.coreutils
              pkgs.curl
              pkgs.git
              pkgs.gnused
              pkgs.jq
              pkgs.nix
              pkgs.nix-prefetch
              pkgs.nix-update
            ];

            XO_NIXPKG_NIXPKGS_PATH = nixpkgs.outPath;
            XO_NIXPKG_UPDATE_IN_DEV_SHELL = "1";
          };
        }
      );

      apps = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          applications = import ./nix/applications.nix {
            inherit binaryCache pkgs;
            tack = pkgs.callPackage "${tack-source}/nix/package.nix" { };
            nixpkgsPath = nixpkgs.outPath;
            planRunner = self.packages.${system}.flake-plan-runner;
          };
          mkApp = package: description: {
            type = "app";
            program = nixpkgs.lib.getExe package;
            meta.description = description;
          };
        in
        {
          cache-doctor = mkApp applications.cacheDoctor "Check named Cachix token permissions without publishing";
          audit-policy = mkApp applications.auditPolicy "Audit effective protection with read-only administration credentials";
          consumer-probe = mkApp applications.consumerProbe "Verify downloaded public product bytes and signatures in a clean store";
          repository-audit = mkApp applications.repositoryAudit "Run the complete repository contract";
          publication-plan = mkApp applications.publicationPlan "Plan and validate native PR-reviewed publications";
          release-proposal = mkApp applications.releaseProposal "Request native PR review of an exact qualified product";
          publication-controller = mkApp applications.publicationController "Publish exact admitted products with durable recovery checkpoints";
          refresh-products = mkApp applications.refreshProducts "Rescan exact retained products without changing approval identity";
          ci-admission = mkApp applications.ciAdmission "Approve CI runs for trusted PR authors";
          queue-preflight = mkApp applications.queuePreflight "Check merge queue runtime credential";
          rolling-failure = mkApp applications.rollingFailure "Report a preserved failed rolling candidate";
          fetch-evidence = mkApp applications.fetchEvidence "Fetch an authenticated immutable qualification packet";
          security-lint = mkApp applications.securityLint "Validate workflow security and evidence contracts";
          qualify-products = mkApp applications.qualifyProducts "Build complete four-profile runtime security evidence";
          build-reuse = mkApp applications.buildReuse "Build sandboxed candidates and restore authenticated exact CI outputs";
          security-database = mkApp applications.securityDatabase "Prepare one verified run-local vulnerability database";
          ci-verdict = mkApp applications.ciVerdict "Enforce the classified validation result";
          classify-ci = mkApp applications.classifyCi "Classify a CI event into exact validation and publication plans";
          ci = mkApp applications.ci "Run the complete repository validation pipeline";
          security-applicability = mkApp applications.securityApplicability "Revalidate exact source-bound security applicability evidence";
          security-review-all = mkApp applications.securityReviewAll "Review all advisory channels with one verified fresh database";
          security-scan = mkApp applications.securityScan "Scan one XO channel and report unresolved critical findings";
          run-ci-plan =
            mkApp self.packages.${system}.flake-plan-runner
              "Validate and execute a schema-v2 pure flake CI plan";
          publish = mkApp applications.publish "Publish final package closures to Cachix";
          fix-nix-hashes = mkApp applications.fixNixHashes "Repair stale Nix hashes on a trusted Dependabot pull request";
          publish-release = mkApp applications.publishRelease "Publish the immutable project tag as a GitHub release";
          tag-release = mkApp applications.tagRelease "Tag a successfully gated main release";
          tag-xo-release = mkApp applications.tagXoRelease "Tag a newly gated Xen Orchestra latest package release";
          trusted-update = mkApp applications.trustedUpdate "Validate and merge one trusted update";
          queue-automation = mkApp applications.queueAutomation "Queue trusted automation updates";
          update-xo-release = mkApp applications.updateXoRelease "Refresh the latest and stable XO release channels";
          update-xo-rolling = mkApp applications.updateXoRolling "Refresh the rolling XO channel from upstream HEAD";
          prewarm-rolling-candidate = mkApp applications.prewarmRolling "Realize the exact rolling candidate locally";
          prewarm-release-candidate = mkApp applications.prewarmRelease "Realize exact official channel candidates locally";
          prewarm-runtime = mkApp applications.prewarmRuntime "Realize the protected source runtime locally";
          update-xo-upstream = mkApp applications.updateXoRolling "Compatibility alias for the rolling XO updater";
          open-update-pr = mkApp applications.openUpdatePr "Commit and open one allowlisted source update pull request";
          update-devenv-modules = mkApp applications.updateDevenvModules "Refresh native Devenv modules without advancing nixpkgs";
        }
      );

      checks = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          applications = import ./nix/applications.nix {
            inherit binaryCache pkgs;
            tack = pkgs.callPackage "${tack-source}/nix/package.nix" { };
            nixpkgsPath = nixpkgs.outPath;
            planRunner = self.packages.${system}.flake-plan-runner;
          };
          repositoryChecks = import ./nix/repository-checks.nix {
            securityFixtures = self.lib.ciSecurityFixtures.${system};
            inherit
              applications
              pkgs
              self
              ;
          };
        in
        repositoryChecks
        // {
          xo-latest = self.packages.${system}.latest;
          xo-stable = self.packages.${system}.stable;
          xo-rolling = self.packages.${system}.rolling;
          supply-protector-latest = self.packages.${system}.supply-protector-latest;
          supply-protector-stable = self.packages.${system}.supply-protector-stable;
          supply-protector-rolling = self.packages.${system}.supply-protector-rolling;
          xen-orchestra-ce = self.packages.${system}.latest;
          xo-fuse-linkage = self.packages.${system}.latest;
          xo-server-service = import ./nix/tests/xo-server-service.nix {
            inherit pkgs;
            xen-orchestra-ce = self.packages.${system}.latest;
          };
          libvhdi =
            let
              inherit (self.packages.${system}) libvhdi;
            in
            assert pkgs.lib.assertMsg (libvhdi.fuseBackend == "fuse3") "libvhdi must use FUSE 3";
            libvhdi;
        }
      );
    };
}
