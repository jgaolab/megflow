#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import mne
import argparse
from mne.preprocessing import read_ica
import matplotlib.pyplot as plt
from utils import load_bad_chn_seg
from detector_qc import check_fit, read_json
from pathlib import Path

def load_exclude_components(exclude_file):
    """
    Load components to exclude from the specified text file.
    Each line in the text file should contain one component index.
    """
    exclude = []
    with open(exclude_file, 'r') as f:
        for line in f:
            try:
                exclude.append(int(line.strip()))
            except ValueError:
                print(f"Skipping invalid line in exclude file: {line.strip()}")
    return exclude

def apply_ica(raw_file, ica_file, exclude_file, output_file, output_dir, fname_bad_channels, fname_bad_segments):
    check_fit(ica_file, fname_bad_channels, fname_bad_segments)
    if read_json(Path(exclude_file).parent / "ica_label_qc.json").get("aborted"):
        raise RuntimeError("ICA classification aborted. Rerun classification before applying ICA.")
    scores = read_json(Path(exclude_file).parent / "ecg_eog_scores.json")
    if scores.get("marked_components", {}).get("review_required"):
        raise RuntimeError("ICA basis changed; review and save the preserved manual selection before applying ICA.")
    # Load raw data
    raw = mne.io.read_raw_fif(raw_file, preload=True)
    raw = load_bad_chn_seg(raw, fname_bad_channels, fname_bad_segments)

    # Load ICA data
    ica = read_ica(ica_file)

    # Load components to exclude
    exclude = load_exclude_components(exclude_file)
    ica.exclude = exclude
    print(f"Excluding components: {exclude}")

    # Apply ICA to clean the data
    raw_cleaned = raw.copy()
    ica.apply(raw_cleaned)

    # Save cleaned raw data
    raw_cleaned.save(output_file, overwrite=True)
    print(f"Cleaned MEG data saved to {output_file}")

    # Generate quality assurance plots
    os.makedirs(output_dir, exist_ok=True)

    for kind in ("mag", "grad"):
        if len(mne.pick_types(raw.info, meg=kind, ref_meg=False, exclude="bads")):
            fig = ica.plot_overlay(raw, exclude=exclude, picks=kind, show=False)
            fig.set_size_inches(12, 8)
            fig.savefig(os.path.join(output_dir, f"ica_overlay_{kind}.png"), dpi=150)
            plt.close(fig)

    # Plot and save PSD before cleaning
    fig_psd_before = raw.compute_psd(picks='meg').plot(show=False)
    fig_psd_before.savefig(os.path.join(output_dir, "raw_psd.png"), dpi=150)
    plt.close(fig_psd_before)

    # Plot and save PSD after cleaning
    fig_psd_after = raw_cleaned.compute_psd(picks='meg').plot(show=False)
    fig_psd_after.savefig(os.path.join(output_dir, "ica_psd.png"), dpi=150)
    plt.close(fig_psd_after)

def parse_arguments():
    parser = argparse.ArgumentParser(description="Apply ICA to remove artifact components from MEG data.")
    parser.add_argument('--raw_file', required=True, help='Path to the raw MEG file')
    parser.add_argument('--ica_file', required=True, help='Path to the ICA file')
    parser.add_argument('--exclude_file', required=True, help='Path to the text file specifying components to exclude')
    parser.add_argument('--output_file', required=True, help='Path to save the cleaned MEG file')
    parser.add_argument('--output_dir', required=True, help='Path to save quality assurance plots')
    parser.add_argument('--fname_bad_channels', required=True, help='Path to the bad channels file')
    parser.add_argument('--fname_bad_segments', required=True, help='Path to the bad segments file')
    return parser.parse_args()
def main():
    args = parse_arguments()
    apply_ica(
        args.raw_file,
        args.ica_file,
        args.exclude_file,
        args.output_file,
        args.output_dir,
        args.fname_bad_channels,
        args.fname_bad_segments,
    )

if __name__ == "__main__":
    main()
