#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
[[ ${CLASSIFY_RESULT:?} == success ]]
[[ ${PREFLIGHT_RESULT:?} == success ]]
[[ ${VALIDATE_ENABLED:?} == true || $VALIDATE_ENABLED == false ]]
[[ ${ATTEST_ENABLED:?} == true || $ATTEST_ENABLED == false ]]
if [[ ${ATTEST_ENABLED:?} == true ]]; then
  [[ ${ATTEST_RESULT:?} == success ]]
else
  [[ ${ATTEST_RESULT:?} == skipped ]]
fi
if [[ ${VALIDATE_ENABLED:?} == true ]]; then
  [[ ${VALIDATE_RESULT:?} == success ]]
else
  [[ ${VALIDATE_RESULT:?} == skipped ]]
fi
