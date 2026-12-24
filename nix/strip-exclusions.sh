# SPDX-License-Identifier: Apache-2.0
# shellcheck shell=bash
# Sourced by preFixup. Keep the platform exclusions and the normal stdenv
# strip/ranlib path for native addons, archives, libraries and tools.
stripExclude+=(
  '*.js' '*.ts' '*.json' '*.map' '*.mjs' '*.cjs' '*.cts' '*.mts' '*.tsx' '*.vue'
  '*.md' '*.mdx' '*.markdown' '*.txt' '*.yml' '*.yaml'
  # Use exact names for metadata. Extensionless binaries such as turbo
  # and vectura still need stripping.
  LICENSE license License LICENCE LICENSE-MIT
  .npmignore .gitignore .gitattributes .editorconfig .eslintrc .eslintignore
  .nycrc .jshintrc .babelrc Makefile yarn.lock
  '*.flow' '*.tsbuildinfo' '*.h' '*.hh' '*.cc' '*.c' '*.rs' '*.gyp' '*.gypi'
  '*.jst' '*.hbs' '*.css' '*.scss' '*.less' '*.html' '*.svg' '*.png' '*.woff' '*.woff2'
)
