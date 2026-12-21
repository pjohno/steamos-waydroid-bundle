#!/usr/bin/env bash
# shellcheck disable=SC2034 # Variables are consumed by sourced installer helpers.
set -Eeuo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
TEST_ROOT=$(mktemp -d)
trap 'rm -rf -- "$TEST_ROOT"' EXIT
export HOME="$TEST_ROOT/home"
mkdir -p "$HOME/Android_Waydroid/test"
source "$REPO_ROOT/libexec/steamos-waydroid/waydroid-profile.sh"
source "$REPO_ROOT/libexec/steamos-waydroid/installer-functions.sh"
waydroid_user_home() { printf '%s\n' "$HOME"; }
zenity() {
	printf '%s\n' "$*" >>"$TEST_ROOT/prompts"
	printf '%s\n' "$CHOICE"
	return "$PROMPT_STATUS"
}
reset_selection() {
	resolve_waydroid_profile main
	ANDROID_HOME=${WAYDROID_IMAGE%/*}
	REPAIR_MODE=false
	AUTO_REPAIR_MODE=false
	TEST_INSTALL_MODE=false
	REINSTALL_ANDROID_MODE=false
	CHOICE='Stay with test image only'
	PROMPT_STATUS=0
	unset XDG_DATA_HOME
	rm -f "$TEST_ROOT/prompts"
}

# A fresh install must not prompt.
reset_selection
select_existing_android_profile
[[ ! -e "$TEST_ROOT/prompts" && "$WAYDROID_PROFILE" == main ]]

printf 'test image sentinel\n' >"$HOME/Android_Waydroid/test/waydroid.img"
reset_selection
select_existing_android_profile
[[ "$WAYDROID_PROFILE" == test && "$REPAIR_MODE" == true ]]
[[ "$TEST_INSTALL_MODE" == false && "$AUTO_REPAIR_MODE" == true ]]
[[ "$ANDROID_HOME" == "$HOME/Android_Waydroid/test" ]]
[[ "$XDG_DATA_HOME" == "$HOME/.local/share/waydroid-test" ]]

reset_selection
REPAIR_MODE=true
CHOICE='Install/fix standard image'
select_existing_android_profile
[[ "$WAYDROID_PROFILE" == main && "$REPAIR_MODE" == false ]]
[[ ! -v XDG_DATA_HOME ]]
[[ ! -e "$HOME/Android_Waydroid/waydroid.img" ]]
[[ $(cat "$HOME/Android_Waydroid/test/waydroid.img") == 'test image sentinel' ]]

# Cancellation and an empty selection stop the flow.
for PROMPT_STATUS in 1 0; do
	CHOICE=''
	if select_existing_android_profile; then
		echo 'Image selection unexpectedly accepted cancellation/empty selection.' >&2
		exit 1
	fi
done

# Explicit install/reinstall operations do not enter the repair selection.
reset_selection
TEST_INSTALL_MODE=true
select_existing_android_profile
[[ ! -e "$TEST_ROOT/prompts" ]]
reset_selection
REINSTALL_ANDROID_MODE=true
select_existing_android_profile
[[ ! -e "$TEST_ROOT/prompts" ]]

# A standard image remains authoritative when both profiles exist.
reset_selection
touch "$WAYDROID_IMAGE"
select_existing_android_profile
[[ ! -e "$TEST_ROOT/prompts" && "$WAYDROID_PROFILE" == main ]]
rm "$WAYDROID_IMAGE"
ln -s "$TEST_ROOT/missing" "$WAYDROID_IMAGE"
select_existing_android_profile
[[ ! -e "$TEST_ROOT/prompts" && "$WAYDROID_PROFILE" == main ]]

printf 'ok - installer selects existing standard or test Android images safely\n'
