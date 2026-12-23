#!/usr/bin/env bash
# Fetch the files of the default embedding model into a directory, for the inference container,
# which has no way out of the machine. Usage: deploy/fetch-model.sh <directory>
#
# The only host contacted is huggingface.co (and the storage it redirects to), and only to
# download these files. Each is checked against the hash below, those already there as well, so
# the script can be run again. It opens the directory to every user of the machine, and therefore
# refuses one that holds anything else.
set -euo pipefail

# The commit docker-compose.dev.yml uses too (tests/deploy/test_pins.py compares them).
readonly BASE_URL=https://huggingface.co/intfloat/multilingual-e5-small/resolve/614241f622f53c4eeff9890bdc4f31cfecc418b3
readonly MODEL_FILES="\
69137736cab8b8903a07fe8afaafdda25aac55415a12a55d1bffa9f581abf959 config.json
a1d6bc8734a6f635dc158508bef000f8e2e5a759c7d92f984b2c86e5ff53425b tokenizer_config.json
948201d8329907aae938fa62f9ceeed53f5694dacc2b87b9f3b78b37ee986529 sentence_bert_config.json
987f7a67a38fa564c849bb5d277c52ab9088a84368fc0be31a354125aebb12a0 1_Pooling/config.json
0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39 tokenizer.json
ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665 onnx/model.onnx"

if [[ $# -ne 1 ]]; then
    echo "Usage: $0 <directory>" >&2
    exit 2
fi
mkdir -p "$1"
cd "$1"

known="."
while read -r _ file; do
    known+=$'\n'"./$(dirname "$file")"$'\n'"./$file"$'\n'"./$file.partial"
done <<<"$MODEL_FILES"
present="$(find .)"
# 1 is grep's status when it finds nothing; any other is an error, and ends the script.
strange="$(grep --invert-match --line-regexp --fixed-strings "$known" <<<"$present")" || [[ $? == 1 ]]
if [[ -n "$strange" ]]; then
    echo "$PWD holds something else than the model: ${strange%%$'\n'*}" >&2
    echo "Nothing was fetched. Give the model a directory of its own." >&2
    exit 1
fi

while read -r sha256 file; do
    if ! sha256sum --check --status <<<"$sha256  $file" &>/dev/null; then
        echo "Fetching $file"
        mkdir -p "$(dirname "$file")"
        curl --fail --location --silent --show-error --output "$file.partial" "$BASE_URL/$file"
        sha256sum --check --quiet <<<"$sha256  $file.partial"
        mv "$file.partial" "$file"
    fi
done <<<"$MODEL_FILES"

# The container reads them as a user of its own.
chmod -R u=rwX,go=rX .
echo "The model is complete in $PWD."
