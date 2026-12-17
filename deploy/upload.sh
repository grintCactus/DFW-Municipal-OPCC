#!/usr/bin/env bash
# Sends the package to the server and installs it there, beside version 1.
#
#     DEPLOY_HOST=<public IP> DEPLOY_KEY=<path to the SSH private key> bash deploy/upload.sh
#
#   DEPLOY_HOST   the server; the page is then at https://dfw-opcc.<IP with dashes>.sslip.io
#   DEPLOY_KEY    the SSH private key (the owner keeps it; never in this repository)
#   DEPLOY_USER   ubuntu when not given
#
# Before it: deploy/tools/build_package.py and deploy/tools/check_package.py. A package that has not passed is not sent.
# It writes into ~/dfw-opcc/package and ~/dfw-opcc/server; what setup.sh then does on the server stands at the head of
# deploy/server/setup.sh. The key for DeepSeek and the access code are the owner's, in ~/dfw-opcc/secrets: they are never sent.
set -euo pipefail
: "${DEPLOY_HOST:?set DEPLOY_HOST to the public IP of the server}"
: "${DEPLOY_KEY:?set DEPLOY_KEY to the SSH private key file}"
cd "$(dirname "${BASH_SOURCE[0]}")/.."
TO="${DEPLOY_USER:-ubuntu}@$DEPLOY_HOST"
SSH="ssh -i $DEPLOY_KEY -o BatchMode=yes -o StrictHostKeyChecking=yes"
.venv/bin/python -B deploy/tools/check_package.py --passed \
  || { echo "STOP: this package has not passed deploy/tools/check_package.py"; exit 2; }

$SSH "$TO" 'mkdir -p ~/dfw-opcc/package ~/dfw-opcc/server'
rsync -az --delete -e "$SSH" deploy/dfw_package/ "$TO:dfw-opcc/package/"
rsync -az --delete --exclude .env -e "$SSH" deploy/server/ "$TO:dfw-opcc/server/"
$SSH "$TO" "cd ~/dfw-opcc/server && ./setup.sh dfw-opcc.${DEPLOY_HOST//./-}.sslip.io"
