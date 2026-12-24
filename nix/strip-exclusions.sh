# SPDX-License-Identifier: Apache-2.0
# Sourced by preFixup. Leave native addons, archives, libraries and extensionless
# executables on the normal stdenv strip/ranlib path. Keep any platform exclusions.
stripExclude+=(
  '*.js' '*.cjs' '*.mjs' '*.ts' '*.cts' '*.mts' '*.map' '*.vue'
  '*.json' '*.yml' '*.yaml' '*.md' '*.mdx' '*.markdown' '*.txt'
  '*.css' '*.scss' '*.html' '*.svg' '*.png' '*.woff' '*.woff2'
)
