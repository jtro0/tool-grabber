import yaml
import requests
import os
import shutil
import re
import fnmatch  # Added for wildcard matching
import zipfile  # Added for archive handling
import tarfile  # Added for archive handling
import gzip     # Added for archive handling
import lzma     # Added for archive handling
import bz2      # Added for archive handling
import platform  # Added
import subprocess  # Added
from packaging.version import parse as parse_version
from packaging.version import InvalidVersion  # Added for robust version parsing
from pathlib import Path
import argparse


CONFIG_FILE = "tools.yaml"
DOWNLOAD_DIR = Path("out")
LATEST_VERSIONS_MD = "out/latest_versions.md"
DEFAULT_VERSIONS_TO_KEEP = -1  # -1 means keep all versions


def load_config():
    """Loads the tool configuration from the YAML file."""
    try:
        with open(CONFIG_FILE, 'r') as f:
            config = yaml.safe_load(f)
        return config.get('tools', {})  # Expecting a dict of categories
    except FileNotFoundError:
        print(f"Error: Configuration file '{CONFIG_FILE}' not found.")
        return {}
    except yaml.YAMLError as e:
        print(f"Error parsing YAML file '{CONFIG_FILE}': {e}")
        return {}


def fetch_github_release_info(feed_url):
    """Fetches the latest release tag and assets list from GitHub API."""
    try:
        headers = {"Accept": "application/vnd.github.v3+json"}
        response = requests.get(feed_url, headers=headers)
        response.raise_for_status()
        releases = response.json()
        if not releases:
            return None, [], "No releases found."

        latest_release = releases[0]  # Assuming the first one is the latest
        version_tag = latest_release.get('tag_name') or latest_release.get('name')
        assets = latest_release.get('assets', [])

        if not version_tag:
            return None, [], "Could not determine version from release."

        return version_tag, assets, None  # Return version_tag, assets_list, and no error

    except requests.exceptions.RequestException as e:
        return None, [], f"Error fetching GitHub release info: {e}"
    except ValueError as e:  # Handles JSON decoding errors
        return None, [], f"Error decoding GitHub API response: {e}"


def find_asset_in_list(assets_list, asset_name_pattern):
    """Finds a specific asset in a list of assets using wildcard matching."""
    for asset in assets_list:
        if asset['name'] == asset_name_pattern:
            return asset
        if fnmatch.fnmatch(asset['name'], asset_name_pattern):
            return asset
    return None


def download_file(url, dest_folder, file_name):
    """Downloads a file to a specified destination."""
    os.makedirs(dest_folder, exist_ok=True)
    dest_path = Path(dest_folder) / file_name
    try:
        print(f"Downloading {file_name} from {url} to {dest_path}...")
        with requests.get(url, stream=True) as r:
            r.raise_for_status()
            with open(dest_path, 'wb') as f:
                for chunk in r.iter_content(chunk_size=8192):
                    f.write(chunk)
        print(f"Successfully downloaded {file_name}.")
        return dest_path
    except requests.exceptions.RequestException as e:
        print(f"Error downloading {file_name}: {e}")
        return None


def manage_old_versions(tool_download_dir: Path, versions_to_keep: int):
    """Removes old versions of a tool, keeping the specified number."""
    if versions_to_keep == -1:
        print(f"        Keeping all versions for {tool_download_dir}")
        return

    if not tool_download_dir.exists():
        return

    # Ensure tool_download_dir is a Path object
    tool_download_dir = Path(tool_download_dir)

    versions = [d.name for d in tool_download_dir.iterdir() if d.is_dir() and d.name != 'latest']

    if not versions:
        return

    try:
        # Attempt to sort by semantic versioning
        versions.sort(key=parse_version, reverse=True)
    except InvalidVersion:
        print(f"        Warning: Some directory names in {tool_download_dir} do not follow semantic versioning. Falling back to alphanumeric sort for version management.")
        versions.sort(reverse=True) # Fallback to simple string sort

    if len(versions) > versions_to_keep:
        versions_to_delete = versions[versions_to_keep:]
        for version_str in versions_to_delete:
            dir_to_delete = tool_download_dir / version_str
            print(f"        Deleting old version: {dir_to_delete}")
            shutil.rmtree(dir_to_delete)


def get_latest_direct_link(item_feed_url, filename_version_regex=None, expected_filename=None):
    """
    Handles direct download links. Tries to get version from Content-Disposition or filename.
    The 'expected_filename' is the 'name' from the YAML's download item.
    """
    try:
        response = requests.head(item_feed_url, allow_redirects=True)
        response.raise_for_status()

        content_disposition = response.headers.get('Content-Disposition')
        actual_file_name = None
        version = None

        if content_disposition:
            fn_match = re.search(r'filename\*?=([^;]+)', content_disposition, re.IGNORECASE)
            if fn_match:
                file_name_encoded = fn_match.group(1).strip()
                if file_name_encoded.lower().startswith("utf-8''"):
                    import urllib.parse
                    actual_file_name = urllib.parse.unquote(file_name_encoded[len("utf-8''"):])
                else:
                    actual_file_name = file_name_encoded.strip('"')

        if not actual_file_name:  # Fallback to URL path if no Content-Disposition
            from urllib.parse import urlparse
            parsed_url = urlparse(item_feed_url)
            actual_file_name = os.path.basename(parsed_url.path)

        if not actual_file_name:  # If still no filename, use the expected_filename from YAML
            actual_file_name = expected_filename
            if not actual_file_name:
                return None, item_feed_url, None, "Could not determine filename for direct link."

        # Try to extract version from filename using regex if provided
        if filename_version_regex and actual_file_name:
            match = re.search(filename_version_regex, actual_file_name)
            if match:
                version = match.group(1)  # Assuming first capture group is the version

        if not version:  # If no version extracted, use a placeholder or skip versioning logic
            print(f"Warning: Could not extract version for {actual_file_name} from {item_feed_url}. Using filename as version or ETag/Last-Modified for updates.")
            version = actual_file_name  # This is a fallback, not ideal for true versioning.

        return version, item_feed_url, actual_file_name, None  # version, download_url, actual_filename, error

    except requests.exceptions.RequestException as e:
        return None, None, None, f"Error fetching direct link info: {e}"

def create_link(base_dir: Path, item_name: str, target: Path, link_name: str = "latest"):
    if platform.system() == "Windows":
        shortcut_file_path = base_dir / f"{link_name}.lnk"
        print(f"      Attempting to create Windows shortcut: {shortcut_file_path} -> {target}")
        try:
            # Remove existing shortcut/file/directory at the target path
            if shortcut_file_path.is_symlink(): # Should not happen with .lnk but good for safety
                print(f"      Removing existing symlink named: {shortcut_file_path}")
                shortcut_file_path.unlink()
            elif shortcut_file_path.exists():
                if shortcut_file_path.is_dir():
                    print(f"      Removing existing directory named: {shortcut_file_path}")
                    shutil.rmtree(shortcut_file_path)
                else:
                    print(f"      Removing existing file: {shortcut_file_path}")
                    shortcut_file_path.unlink()

            # PowerShell command parts must escape single quotes for PowerShell strings
            # Ensure paths are absolute for PowerShell
            ps_target = str(target.resolve()).replace("'", "''")
            ps_link = str(shortcut_file_path.resolve()).replace("'", "''")

            ps_command = f"""
    $WshShell = New-Object -ComObject WScript.Shell
    $Shortcut = $WshShell.CreateShortcut('{ps_link}')
    $Shortcut.TargetPath = '{ps_target}'
    $Shortcut.Description = 'Latest version of {item_name}'
    $Shortcut.Save()
    """
            completed_process = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_command],
                capture_output=True, text=True, shell=False # shell=False is safer
            )
            if completed_process.returncode == 0:
                print(f"      Successfully created shortcut: {shortcut_file_path}")
            else:
                print(f"      ERROR: Failed to create shortcut using PowerShell for '{item_name}'.")
                print(f"      Return code: {completed_process.returncode}")
                if completed_process.stdout:
                    print(f"      Stdout: {completed_process.stdout.strip()}")
                if completed_process.stderr:
                    print(f"      Stderr: {completed_process.stderr.strip()}")
        except Exception as e_ps:
            print(f"      ERROR: An unexpected error occurred while creating shortcut for '{item_name}': {e_ps}")
    else:
        # Non-Windows: Create a symlink
        symlink_path = base_dir / link_name
        print(f"      Attempting to create symlink: {symlink_path} -> {target}")
        try:
            if symlink_path.is_symlink():
                print(f"      Removing existing '{link_name}' symlink at {symlink_path}")
                symlink_path.unlink()
            elif symlink_path.exists():
                print(f"      Removing existing file/directory named '{link_name}' at {symlink_path}")
                if symlink_path.is_dir():
                    shutil.rmtree(symlink_path)
                else:
                    symlink_path.unlink()
            
            os.symlink(str(target), str(symlink_path), target_is_directory=True)
            print(f"      Successfully created 'latest' symlink at {symlink_path}")
        except OSError as e_os:
            # Retain specific OSError handling for symlinks (e.g., for non-Windows permission issues)
            print(f"      WARNING: Could not create/update 'latest' symlink for '{item_name}' at {symlink_path}. OS Error: {e_os}")
        except Exception as e_generic:
            print(f"      ERROR: An unexpected error occurred while creating symlink for '{item_name}' at {symlink_path}: {e_generic}")

def extract_archive(archive_path: Path, extract_to_dir: Path):
    """Extracts an archive or decompresses a file to the specified directory."""
    archive_name = archive_path.name
    print(f"        Attempting to extract/decompress: {archive_name} into {extract_to_dir}")
    extracted_or_decompressed = False
    try:
        if not archive_path.is_file():
            print(f"        ERROR: Archive path {archive_path} is not a file.")
            return

        if archive_name.endswith(".zip"):
            with zipfile.ZipFile(archive_path, 'r') as zip_ref:
                zip_ref.extractall(extract_to_dir)
            print(f"        Successfully extracted ZIP: {archive_name}")
            extracted_or_decompressed = True
        elif tarfile.is_tarfile(archive_path):  # Handles .tar, .tar.gz, .tgz, .tar.bz2, .tar.xz etc.
            with tarfile.open(archive_path, 'r:*') as tar_ref:
                tar_ref.extractall(extract_to_dir)
            print(f"        Successfully extracted TAR: {archive_name}")
            extracted_or_decompressed = True
        elif archive_name.endswith(".gz"):
            output_filename = archive_path.stem  # file.txt from file.txt.gz
            output_path = extract_to_dir / output_filename
            with gzip.open(archive_path, 'rb') as f_in:
                with open(output_path, 'wb') as f_out:
                    shutil.copyfileobj(f_in, f_out)
            print(f"        Successfully decompressed GZ: {archive_name} to {output_path.name}")
            extracted_or_decompressed = True
        elif archive_name.endswith(".xz"):
            output_filename = archive_path.stem  # file.so from file.so.xz
            output_path = extract_to_dir / output_filename
            with lzma.open(archive_path, 'rb') as f_in:
                with open(output_path, 'wb') as f_out:
                    shutil.copyfileobj(f_in, f_out)
            print(f"        Successfully decompressed XZ: {archive_name} to {output_path.name}")
            extracted_or_decompressed = True
        elif archive_name.endswith(".bz2"):
            output_filename = archive_path.stem  # file.txt from file.txt.bz2
            output_path = extract_to_dir / output_filename
            with bz2.open(archive_path, 'rb') as f_in:
                with open(output_path, 'wb') as f_out:
                    shutil.copyfileobj(f_in, f_out)
            print(f"        Successfully decompressed BZ2: {archive_name} to {output_path.name}")
            extracted_or_decompressed = True
        else:
            print(f"        File {archive_name} is not a recognized type for automatic extraction/decompression.")
            return

    except (zipfile.BadZipFile, tarfile.TarError, EOFError, lzma.LZMAError, bz2.BZ2Error, shutil.ReadError) as e:
        print(f"        ERROR: Failed to extract/decompress {archive_name}. Error: {e}")
    except Exception as e:
        print(f"        ERROR: An unexpected error occurred during extraction of {archive_name}: {e}")


def clean_version_string(version_str):
    """Attempts to extract a cleaner version (e.g., X.Y.Z) from a string."""
    match = re.search(r'(\d+\.\d+(\.\d+)?(\.\d+)?)', str(version_str))  # Matches X.Y, X.Y.Z, X.Y.Z.A
    if match:
        return match.group(1)
    # Fallback for versions like v1.2.3 or Name_1.2.3_extra
    match = re.search(r'[vV]?_?(\d+\.\d+(\.\d+)?(\.\d+)?)[\s_-]?', str(version_str))
    if match:
        return match.group(1)
    return str(version_str)  # Return original if no common pattern found


def main():
    global DOWNLOAD_DIR, CONFIG_FILE, LATEST_VERSIONS_MD, DEFAULT_VERSIONS_TO_KEEP

    parser = argparse.ArgumentParser(description="Tool Grabber: A utility to download and manage development tools.")
    parser.add_argument(
        '-d',
        '--download-dir',
        type=Path,
        default=DOWNLOAD_DIR,
        help=f"The base directory for downloads. Default: {DOWNLOAD_DIR}"
    )
    parser.add_argument(
        '-c',
        '--config',
        type=str,
        default=CONFIG_FILE,
        help=f"Path to the configuration YAML file. Default: {CONFIG_FILE}"
    )
    parser.add_argument(
        '-l',
        '--latest-versions-md',
        type=str,
        default=LATEST_VERSIONS_MD,
        help=f"Path to the output markdown file for latest versions. Default: {LATEST_VERSIONS_MD}"
    )
    parser.add_argument(
        '--versions-to-keep',
        type=int,
        default=DEFAULT_VERSIONS_TO_KEEP,
        help=f"Default number of versions to keep for each tool. Default: {DEFAULT_VERSIONS_TO_KEEP} (all)."
    )

    args = parser.parse_args()

    # Update global configuration variables from command-line arguments
    DOWNLOAD_DIR = args.download_dir
    CONFIG_FILE = args.config
    LATEST_VERSIONS_MD = args.latest_versions_md
    DEFAULT_VERSIONS_TO_KEEP = args.versions_to_keep

    print(f"Configuration:")
    print(f"  - Download Directory: {DOWNLOAD_DIR.resolve()}")
    print(f"  - Config File: {Path(CONFIG_FILE).resolve()}")
    print(f"  - Latest Versions MD: {Path(LATEST_VERSIONS_MD).resolve()}")
    print(f"  - Default Versions to Keep: {DEFAULT_VERSIONS_TO_KEEP}")

    tool_categories = load_config()
    if not tool_categories:
        print("No tool categories configured or error loading config. Exiting.")
        return

    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    latest_versions_data = []

    for category_name, tool_groups in tool_categories.items():
        print(f"\nProcessing Category: {category_name}")
        category_path = DOWNLOAD_DIR / category_name.lower().replace(' ', '_')

        for tool_group_config in tool_groups:
            tool_group_name = tool_group_config.get('name')
            group_feed_url = tool_group_config.get('feed_url')  # For GitHub, this is the releases API URL
            group_feed_type = tool_group_config.get('feed_type')
            group_versions_to_keep = tool_group_config.get('versions_to_keep', DEFAULT_VERSIONS_TO_KEEP)
            group_executable = tool_group_config.get('executable')
            
            if not tool_group_name:
                print(f"Skipping tool group in category '{category_name}' due to missing name.")
                continue

            print(f"  Processing Tool Group: {tool_group_name}")

            latest_gh_version_tag = None
            gh_assets_list = []
            gh_error_message = None
            if group_feed_type == "github_releases":
                if not group_feed_url:
                    print(f"    Skipping GitHub tool group '{tool_group_name}' due to missing feed_url.")
                    continue
                latest_gh_version_tag, gh_assets_list, gh_error_message = fetch_github_release_info(group_feed_url)
                if gh_error_message:
                    print(f"    Error fetching GitHub info for {tool_group_name}: {gh_error_message}")
                    latest_versions_data.append({
                        "category": category_name,
                        "tool_group": tool_group_name,
                        "item_path_segment": "N/A",
                        "version": "Error",
                        "asset_name": gh_error_message,
                        "is_error": True
                    })
                    continue
                if not latest_gh_version_tag:
                    print(f"    Could not determine latest version for GitHub group {tool_group_name}.")
                    latest_versions_data.append({
                        "category": category_name,
                        "tool_group": tool_group_name,
                        "item_path_segment": "N/A",
                        "version": "Error",
                        "asset_name": "Could not determine version tag.",
                        "is_error": True
                    })
                    continue

            for download_item in tool_group_config.get('downloads', []):
                item_name_pattern = download_item.get('name')
                item_feed_url = download_item.get('feed_url', group_feed_url)
                item_feed_type = download_item.get('feed_type', group_feed_type)
                item_path_segment_name = download_item.get('path_segment')
                item_versions_to_keep = download_item.get('versions_to_keep', group_versions_to_keep)
                item_filename_version_regex = download_item.get('filename_version_regex')

                if not item_name_pattern:
                    print(f"    Skipping download item in '{tool_group_name}' due to missing 'name' pattern.")
                    continue

                if not item_path_segment_name:
                    item_path_segment_name = item_name_pattern.split('*')[0].strip('_- ')
                    if not item_path_segment_name:
                        item_path_segment_name = re.sub(r'[^a-zA-Z0-9_.-]', '_', item_name_pattern)

                print(f"    Processing Download: {item_name_pattern} (as {item_path_segment_name})")

                latest_version = None
                download_url = None
                actual_asset_name = None
                error_message = None

                if item_feed_type == "github_releases":
                    latest_version = latest_gh_version_tag
                    matched_asset = find_asset_in_list(gh_assets_list, item_name_pattern)
                    if matched_asset:
                        download_url = matched_asset['browser_download_url']
                        actual_asset_name = matched_asset['name']
                    else:
                        error_message = f"Asset matching pattern '{item_name_pattern}' not found in release {latest_version}."

                elif item_feed_type == "direct_link_with_version_in_filename":
                    latest_version, download_url, actual_asset_name, error_message = get_latest_direct_link(
                        item_feed_url, item_filename_version_regex, item_name_pattern
                    )
                else:
                    error_message = f"Unsupported feed type: {item_feed_type}"

                if error_message:
                    print(f"      Error for {item_name_pattern}: {error_message}")
                    latest_versions_data.append({
                        "category": category_name,
                        "tool_group": tool_group_name,
                        "item_path_segment": item_path_segment_name,
                        "version": "Error",
                        "asset_name": error_message,
                        "is_error": True
                    })
                    continue

                if not latest_version or not download_url or not actual_asset_name:
                    print(f"      Could not determine download details for {item_name_pattern}. Skipping.")
                    latest_versions_data.append({
                        "category": category_name,
                        "tool_group": tool_group_name,
                        "item_path_segment": item_path_segment_name,
                        "version": "Error",
                        "asset_name": "Could not retrieve version/download information.",
                        "is_error": True
                    })
                    continue

                print(f"      Latest version for {item_path_segment_name}: {latest_version}, Asset: {actual_asset_name}")
                latest_versions_data.append({
                    "category": category_name,
                    "tool_group": tool_group_name,
                    "item_path_segment": item_path_segment_name,
                    "version": latest_version,
                    "asset_name": actual_asset_name,
                    "is_error": False
                })

                try:
                    parsed_v = parse_version(str(latest_version))
                    safe_version_str = str(parsed_v)
                except InvalidVersion:
                    safe_version_str = re.sub(r'[^a-zA-Z0-9_.-]', '_', str(latest_version))

                tool_specific_download_base_dir = category_path / tool_group_name.lower().replace(' ', '_') / item_path_segment_name
                version_download_dir = tool_specific_download_base_dir / safe_version_str
                downloaded_file_path = version_download_dir / actual_asset_name

                if downloaded_file_path.exists():
                    print(f"      Version {latest_version} of {item_path_segment_name} ({actual_asset_name}) already downloaded.")
                else:
                    print(f"      Downloading {actual_asset_name} (version {latest_version})...")
                    dl_success_path = download_file(download_url, version_download_dir, actual_asset_name)
                    if not dl_success_path:
                        print(f"      Download failed for {actual_asset_name}. Skipping further processing for this item.")
                        continue

                if downloaded_file_path.is_file():
                    extract_archive(downloaded_file_path, version_download_dir)
                elif not downloaded_file_path.exists() and not any(version_download_dir.iterdir()):
                    print(f"      Skipping extraction: {downloaded_file_path} does not exist and its directory is empty.")
                elif not downloaded_file_path.is_file():
                    print(f"      Skipping extraction: {downloaded_file_path} is not a file.")

                manage_old_versions(tool_specific_download_base_dir, item_versions_to_keep)

                # Create/Update shortcut (Windows) or symlink (other OS) to the latest version
                link_target_dir = version_download_dir  # Absolute path to the versioned folder

                create_link(tool_specific_download_base_dir, item_path_segment_name, link_target_dir)

                # Create executable shortcut if specified
                if group_executable:
                    executable_path = link_target_dir / group_executable
                    if not executable_path.exists():
                        print(f"      WARNING: Specified executable '{group_executable}' does not exist in {link_target_dir}. Skipping executable link creation.")
                    else:
                        create_link(tool_specific_download_base_dir, item_path_segment_name, executable_path, link_name="latest_executable")



    try:
        with open(LATEST_VERSIONS_MD, 'w') as f:
            f.write("# Latest Tool Versions\n\n")

            current_category = None
            sorted_data = sorted(latest_versions_data, key=lambda x: (x['category'].lower(), x['tool_group'].lower(), x['item_path_segment'].lower()))

            for item in sorted_data:
                if item['category'] != current_category:
                    current_category = item['category']
                    f.write(f"## {current_category.replace('_', ' ').title()}\n")

                cleaned_version = clean_version_string(item['version']) if not item['is_error'] else item['version']
                tool_display_name = item['item_path_segment'].replace('_', ' ').title()

                if item['is_error']:
                    f.write(f"- {tool_display_name} ({item['tool_group']}): {cleaned_version} - {item['asset_name']}\n")
                else:
                    f.write(f"- {tool_display_name}: {cleaned_version} ({item['tool_group']}/{item['asset_name']})\n")
            f.write("\n")

        print(f"\nLatest versions summary written to {LATEST_VERSIONS_MD}")
    except IOError as e:
        print(f"Error writing markdown file: {e}")


if __name__ == "__main__":
    main()
