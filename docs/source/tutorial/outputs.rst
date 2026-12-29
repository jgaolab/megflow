Outputs
========

MEGFlow writes Nextflow execution files under ``params.megflow.output_dir`` and
processing derivatives under the dataset ``preproc_dir``. By default:

.. code-block:: text

   preproc_dir = <dataset_output_dir>/preprocessed

Top-Level Output Layout
-----------------------

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Path
     - Description
   * - ``<output_dir>/work/``
     - Nextflow work directory.
   * - ``<output_dir>/static_html_report/nextflow/report.html``
     - Nextflow execution report for a single-dataset run.
   * - ``<output_dir>/static_html_report/nextflow/timeline.html``
     - Nextflow timeline for a single-dataset run.
   * - ``<output_dir>/static_html_report/nextflow/trace.txt``
     - Nextflow process trace. The static report uses it to populate per-subject
       ``Task Details`` when available.
   * - ``<output_dir>/static_html_report/nextflow/nextflow.log``
     - Nextflow driver log when the launcher supplies the documented ``-log`` path.
   * - ``<output_dir>/nextflow.config``
     - Runtime config copied by the distributed Docker entrypoint. Source
       launches do not create this file automatically.
   * - ``<output_dir>/static_html_report/``
     - Portable MEGFlow QC report. Depending on ``static_task_log_mode``, this
       may include packaged Nextflow ``.command*`` log excerpts.
   * - ``<output_dir>/preprocessed/``
     - MEGFlow processing derivatives.

Corpus Output Layout
--------------------

With Docker ``--corpus`` or a source config that sets ``corpus_root``, every
dataset receives an isolated output tree. Dataset names are sanitized for use as
directory names, while the corpus report retains the configured display name.

.. code-block:: text

   <output_dir>/
   |-- datasets/
   |   |-- <dataset_a>/
   |   |   |-- preprocessed/
   |   |   `-- static_html_report/       # MEG/report stages
   |   `-- <dataset_b>/
   |       |-- preprocessed/
   |       `-- static_html_report/       # MEG/report stages
   |-- corpus_static_html_report/
   |   |-- index.html
   |   |-- assets/
   |   |-- data/
   |   |   |-- corpus_summary.json
   |   |   `-- datasets.csv
   |   |-- datasets/                     # bundled portable dataset reports
   |   `-- nextflow/
   |       |-- nextflow.log
   |       |-- report.html
   |       |-- timeline.html
   |       `-- trace.txt
   `-- nextflow.config

``corpus_static_html_report/index.html`` is the cross-dataset entry point. It
links the dataset reports and provides sortable recording and dataset summaries
for comparison, outlier discovery, and prioritizing manual review. The files
under ``corpus_static_html_report/nextflow/`` describe the complete
Nextflow invocation rather than one dataset. They are stored once and linked
from the corpus report instead of being copied into every dataset report.
An anatomy-only dataset has derivatives and reconstructed anatomy but no
dataset-level static MEG report unless a later MEG or ``report`` stage creates
one.

Preprocessed Directory
----------------------

.. list-table::
   :header-rows: 1
   :widths: 32 68

   * - Path
     - Contents
   * - ``preprocessed/<recording>/``
     - Continuous preprocessed raw files, ICA-clean raw files, and selected QA
       plots.
   * - ``preprocessed/quality_control/<recording>/``
     - NormMEG-QC summary JSON, component-score CSV, and NMDQ score figure when
       ``megqc.enabled`` is true.
   * - ``preprocessed/artifact_report/<recording>/``
     - Bad-channel files, detector provenance, bad-segment annotation files,
       DeepReject provenance when enabled, a recording-wide mask heatmap, and
       optional detailed artifact review images.
   * - ``preprocessed/ica_report/<recording>/``
     - ICA model, component labels, ECG/EOG score files, component figures, and
       overlay/PSD plots.
   * - ``preprocessed/epochs/<recording>/``
     - Epoch FIF files, rejection logs, and epoch-level figures.
   * - ``preprocessed/analysis_raw/<recording>/``
     - Exact analysis-ready continuous source input materialized when
       ``source.type = "raw"``. It starts from ``*_clean_raw.fif`` and applies
       ``epochs.preproc`` when configured.
   * - ``preprocessed/covariance/<recording>/``
     - Noise covariance according to the selected mode, conditional
       ``lcmv-data-cov.fif`` and diagnostics when LCMV is selected, and the
       always-present rank and covariance metadata contracts.
   * - ``preprocessed/trans/<recording>/``
     - MEG-MRI transform, coregistration distance CSV, and staged
       coregistration figures.
   * - ``preprocessed/forward_solution/<recording>/``
     - Forward model outputs and head model figures.
   * - ``preprocessed/source_recon/<recording>/``
     - Source reconstruction outputs and visualization figures.
   * - ``preprocessed/logs/``
     - ``megflow_run_manifest.json``. Nextflow logs and execution reports live
       under the report package's ``nextflow/`` directory; the Docker runtime
       config is copied to ``<output_dir>/nextflow.config``.
   * - ``preprocessed/deepprep/``
     - DeepPrep outputs when ``anatomy.method = "deepprep"`` and
       anatomy processing is enabled.
   * - ``preprocessed/pseudomri/<subject>/``
     - Generated pseudo T1 input when ``anatomy.method = "pseudomri"``.

``analysis_raw`` versus the epoch-side analysis Raw
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

For ``source.type = "raw"``, MEGFlow starts from ``*_clean_raw.fif`` and
materializes the exact continuous source target as
``preprocessed/analysis_raw/<recording>/*_analysis-raw.fif``. Configured
``epochs.preproc`` filter, notch-filter, and resample operations are applied to
this copy; the ICA-clean input is not modified. The file is still written when
``epochs.preproc = []`` so the precise continuous input used by covariance,
forward-model metadata, and source reconstruction remains explicit and
cacheable.

For ``source.type = "epochs"``, source reconstruction consumes ``*-epo.fif``
and does not create the central ``analysis_raw`` directory merely for source
processing. If ``epochs.preproc`` is non-empty, a similarly named
``*_analysis-raw.fif`` is instead saved beside the epoch output under
``preprocessed/epochs/<recording>/`` and is used to construct those epochs and
their epoch-based covariance. With an empty list, that epoch-side file is not
created. These two locations therefore describe different execution paths.

FreeSurfer-format anatomy is written to the configured ``fs_subjects_dir``.
In a corpus run without an explicit override this is normally under
``<output_dir>/smri/<dataset_name>/``; it is not a recording derivative.

FreeSurfer (including the pseudo-MRI route) and DeepPrep share one physical
``fsaverage/`` template per subjects directory. The bundled template uses
about 482 MiB and remains readable on the host after the container exits.
Existing, compatible template directories are reused.

If an older output contains an ``fsaverage`` link to
``/opt/freesurfer/subjects/fsaverage``, repair it without rerunning reconstruction.
Use an image containing ``prepare_fsaverage.py`` and mount the **parent**
directory containing both ``fsaverage`` and the individual subject folders:

.. code-block:: bash

   docker run --rm --user "$(id -u):$(id -g)" \
     --mount type=bind,src=/absolute/path/to/subjects,dst=/smri \
     --entrypoint python3 cplmeg/megflow:1.0.0 \
     /program/megflow/prepare_fsaverage.py /smri

Run this once per affected subjects directory, with write access and no
active reconstruction. Custom links are not automatically replaced.

Important Sidecar Files
-----------------------

.. list-table::
   :header-rows: 1
   :widths: 36 64

   * - File pattern
     - Meaning
   * - ``*_preproc-raw.fif``
     - Continuous output from OSL preprocessing.
   * - ``*_opm_qc.json``
     - OPM only: method, effective pre-filter band, screening, spatial rank
       and, for AMM, geometry and time windows. See :ref:`outputs-opm`.
   * - ``*_opm_model.npz``
     - OPM only: fitted spatial model, indices and ordered good channel names.
   * - ``*.summary.json``
     - NormMEG-QC NMDQ score, score metadata, family scores, and processing-gate
       status.
   * - ``*.component_scores.csv``
     - NormMEG-QC component values and reference-calibrated subscores.
   * - ``*.normative_quality_score.png``
     - NMDQ score and metric-family score figure.
   * - ``*_bad_channels.txt``
     - One bad channel name per line.
   * - ``*_bad_channels_description.json``
     - Per-channel detector provenance showing which enabled method marked each
       final bad channel.
   * - ``*_bad_segments.txt``
     - MNE annotation file containing bad time spans.
   * - ``deepreject_summary.json``
     - DeepReject input preprocessing, folds, thresholds, channel probabilities,
       bad-channel decisions, bad intervals, and runtime settings. Check
       :ref:`window scores and coverage <deepreject-window-scores>` to find
       unscored time. Written only when DeepReject runs successfully.
   * - ``check_imgs/artifact_mask_heatmap.jpg``
     - Whole-recording channel-by-time mask overview. This compact image is
       generated even when ``artifact_images_enabled`` is false.
   * - ``*_ica.fif``
     - Fitted ICA model.
   * - ``marked_components.txt``
     - Final ICA component indices selected for exclusion. In automatic mode
       this is the union of enabled ECG, EOG, and outlier categories; a
       preserved manual review may replace that automatic union.
   * - ``ecg_eog_scores.json``
     - Enabled-category ``ecg_indices``, ``eog_indices``, and
       ``outlier_indices``, the resolved ``category_switches``, and method
       provenance. Its
       ``marked_components.auto_indices`` records the automatic category union,
       while ``written_indices`` exactly matches ``marked_components.txt``.
   * - ``*_clean_raw.fif``
     - Continuous raw file after ICA application.
   * - ``*_analysis-raw.fif``
     - Analysis-ready continuous data after optional ``epochs.preproc``. See
       the distinction above: Raw source mode writes it under ``analysis_raw``;
       epoch mode writes it beside the epochs only when preprocessing is
       configured.
   * - ``*-epo.fif``
     - Epoch output.
   * - ``*_reject_epoch_log.txt``
     - Rejected epoch indices and estimated remaining epoch count.
   * - ``bl-cov.fif``
     - Empirical noise covariance from ``epochs`` or ``raw`` mode.
   * - ``noise-cov.fif``
     - Ad hoc noise covariance from ``mne.make_ad_hoc_cov`` (projected for
       HFC/AMM). In ``none`` mode,
       no noise covariance FIF is written.
   * - ``lcmv-data-cov.fif``
     - LCMV data covariance from the exact source Raw/Epochs. This file is not
       generated for minimum-norm-only runs.
   * - ``resolved-rank.json``
     - Resolved target-rank dictionary, ordered common-channel list, and source
       input mode shared by covariance and source reconstruction.
   * - ``covariance-metadata.json``
     - Noise covariance mode plus the noise, data-covariance, and rank files
       expected for that recording. It is present even when the noise mode is
       ``none``.
   * - ``dists.csv``
     - Coregistration distance summary in mm.
   * - ``coreg-trans.fif``
     - MEG-MRI transform used by forward modeling.
   * - ``megflow_run_manifest.json``
     - Pipeline mode, selected stages, path snapshot, and runtime metadata.

The exact set of outputs depends on the effective ``steps`` value in
``params.megflow``. For example,
``meg_artifacts`` does not produce ICA, epoch, covariance, forward, or source
outputs, while ``report`` only rebuilds the static report from existing files.

.. _outputs-opm:

Reviewing OPM denoising
-----------------------

With :ref:`configuration-opm-denoise`, keep the preprocessed FIF, OPM QC JSON
and model NPZ together. The FIF contains the already projected signal.
**Do not apply the matrix a second time.** The recording ID, geometry,
channel order and model checksum are checked on load.

The subject report's **OPM denoising** panel shows the method, coil codes,
order, number of good channels and spatial rank. In ``*_opm_qc.json``:

* ``coil_model`` lists the original and effective coil codes. If
  ``corrected`` is true, review the evidence and confirm that the point
  approximation is appropriate. The input FIF is not rewritten.
* For AMM, compare ``requested_li`` with the numeric ``parameters.li``
  and ``parameters.le``. ``rejected_orders`` records numerical rejections
  among orders meeting the channel-count constraint. ``good_channel_count``
  is measured after pre-screening, before subsequent artifact detection.

* Start with ``bad_channels`` in the QC JSON. ``existing``, ``known``,
  ``flat`` and ``gesd`` give the sources; ``excluded`` lists sensors left out
  of the fit. Check group status: ``too_small`` and ``zero_variance`` are not
  negative test results. The later ``*_bad_channels.txt`` can include more
  exclusions. To restore a pre-excluded sensor, correct the input or
  screening settings and rerun the spatial fit. An incompatible manual list
  raises an error rather than silently reinstating an unprojected sensor.
* ``effective_band_hz`` and ``sfreq`` describe the spatial-step input, not
  the final filter settings. ``output_sfreq`` and ``output_samples`` describe
  the saved FIF. AMM window bounds are zero-based, start-inclusive and
  stop-exclusive **before** subsequent resampling. ``removed`` counts removed
  temporal directions. ``short``, ``negligible_residual`` and ``spatial_only``
  indicate spatial projection without temporal removal.
* ``rank`` describes the spatial matrix, not the final number of ICA
  components. In the NPZ, rows and columns of ``Pin`` follow ``good_ch_names``
  and ``good_indices`` (zero-based). For AMM, ``axis`` is 0/1/2 for X/Y/Z;
  ``R`` rotates coordinates into the Y-major fit frame. The fitted center
  and radii are in metres. ``Pout`` is the external projection. Windowed
  temporal removal is not part of either static matrix.

For :ref:`opm-source`, also check these files:

* ``*-fwd.fif`` already contains the projected forward model. Keep the
  adjacent ``*-fwd.opm.json`` with it. This records the model identifier,
  checksums, retained sensor order and spatial rank bound.
* In ``resolved-rank.json`` and ``covariance-metadata.json``, compare
  ``opm.spatial_rank``, ``opm.noise_rank`` and ``opm.data_rank`` with
  ``rank.mag``, the shared rank actually passed to the solvers. A lower
  value after ICA or channel selection can be expected. See :ref:`opm-rank`.
* Check ``opm.noise_covariance_mode``. Both ``epochs`` and ``raw`` write
  ``bl-cov.fif``; ``ad_hoc`` writes the projected ``noise-cov.fif``.
  For a paired room, ``opm.empty_room`` identifies the input recording,
  physical channel count, input and final sampling rates, and the
  experiment's ICA exclusions. AMM also reports its window count and
  total number of removed temporal components across those windows.
  A room used only as an OPM reference has no separate ICA or source output.
* Do not mix forward, covariance or rank files across runs, even if the
  channel names match. Regenerate older OPM epochs that still contain
  active spatial projections. If any fitted sensor was rejected after the
  spatial step, also refit the older ICA before using its cleaned signal.

Use ``-resume`` to rebuild missing OPM sidecars. Editing the final manual
bad-channel list invalidates the ICA fit, not the earlier spatial model.
An upgrade that changes core scripts can invalidate earlier stages too.
If the ICA basis changes, review the preserved manual component selection
before applying it. Use separate output directories for comparisons.

Artifact Image Policy
---------------------

``artifacts.artifact_images_enabled`` controls detailed waveform and detector
review figures; it does not disable the compact artifact-mask heatmap. The
heatmap gives reports a consistent recording-wide summary without incurring the
cost of all detailed figures. ``artifact_image_n_jobs`` controls parallel image
generation only and does not change artifact decisions. Its automatic value,
and any explicit upper bound, cannot exceed the ``detect_artifacts`` CPU
allocation.

Bad-segment sidecars contain annotations, not shortened data. Samples remain in
the continuous FIF. The normal ICA path carries them into the cleaned raw; the
``meg_epochs,skip_ica`` path loads the bad-channel and bad-segment sidecars into
the preprocessed raw immediately before epoching. ICA fitting and epoch
construction exclude annotated spans according to their own
``reject_by_annotation`` behavior. See :ref:`bad-segment-marking` for the exact
distinction between marking and later exclusion.
