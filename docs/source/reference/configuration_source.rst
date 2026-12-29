.. _configuration-source:

Source and Report Configuration
===============================

This page covers rank resolution, covariance, forward and source modeling,
MNE parameter maps, report settings, and source visualization.

.. _opm-source:

Source imaging after HFC or AMM
--------------------------------

If the first preprocessing step is :ref:`configuration-opm-denoise`,
MEGFlow uses the saved spatial model automatically. No extra enable flag is
needed. First verify sensor positions and the MEG-to-MRI registration.
Choose ``meg_all`` with an existing source space and BEM, or ``all`` to run
anatomy too. Keep bad-channel interpolation disabled in artifacts and epochs.

For example, merge the following settings into the
:ref:`OPM example <example-opm-denoise>`. Replace its existing ``steps``
and retain the paths and the chosen HFC or AMM preprocessing recipe.
This assumes event 1 has a usable pre-stimulus baseline and the analysis
epochs include 0.01–0.4 s. Adapt the **event and time windows** to your task.

.. code-block:: groovy

   params {
     megflow {
       datasets {
         OPM {
           steps = "meg_all"
           rank_policy = "auto"
           covariance {
             noise_covariance_mode = "epochs"
             epochs = [event_id: 1, tmin: -0.2, tmax: 0.0, baseline: null,
                       picks: "mag", preload: true, reject_by_annotation: true]
           }
           source {
             type = "epochs"
             data_type = "mag"
             source_methods = ["dSPM", "LCMV"]
             LCMV {
               data_covariance {
                 tmin = 0.01
                 tmax = 0.4
               }
             }
           }
         }
       }
     }
   }

* Select **only fitted OPM magnetometers**. The normal ``"meg"`` selection
  works when it contains only those sensors. For a recording that also
  contains gradiometers use ``source.data_type = "mag"``. Do not include
  EEG, gradiometers or unprojected magnetometers in the source inputs.
* Use ``source_methods = ["dSPM"]`` to omit LCMV and its data covariance.
  MNE, sLORETA and eLORETA are also available.
* For **continuous** imaging, change ``source.type`` to ``"raw"``; for LCMV
  specify a continuous data window, e.g. ``tmin = 0.0``, ``tmax = null``.

.. _opm-noise:

Choosing a noise model for OPM
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``source.type`` chooses **what to image**. Independently,
``covariance.noise_covariance_mode`` chooses **where the noise comes from**.
Both continuous and epoch-based sources accept the following options:

* **Usable baseline in the experiment:** keep ``"epochs"`` (default) as
  above. The analysis signal has already been projected. Resting data
  do not automatically provide a noise-only baseline.
* **Independent empty room:** use ``"raw"`` below. No events are needed for
  the noise recording. Epoch-based source data still require events.
* **No suitable noise measurement:** use ``"ad_hoc"`` for an assumed sensor
  noise model, not an estimate of actual environmental noise. There is no
  automatic fallback if a measured noise input fails. OPM does not accept
  ``"none"``, even for LCMV alone.

**Empty room.** Replace the covariance block in the example above. Import
both files, e.g. ``sub-01_task-rest_run-01_meg.fif`` and
``sub-01_task-emptr_run-01_meg.fif``. Only the task label changes; set
``raw_covariance_task_id`` to the label without ``task-``. If you filter tasks,
include the reference as well.

.. code-block:: groovy

   params {
     megflow {
       datasets {
         OPM {
           covariance {
             noise_covariance_mode = "raw"
             raw_covariance_task_id = "emptr"
             compute_raw_covariance {
               method = "empirical"
               reject = null
               reject_by_annotation = true
             }
           }
         }
       }
     }
   }

Here ``reject = null`` disables the inherited peak-to-peak cutoff
(``[mag: 4e-12]``); BAD annotations still exclude affected windows. Review
the room and set an appropriate rejection limit if needed.

Supply an **unprojected Raw FIF** with the same input sampling rate,
compatible bandwidth, and every sensor used to fit HFC/AMM. Names may be
reordered. Coil types, units, positions, orientations and coordinate frames
must match. A room does not need the participant's head transform. A missing
or bad fitted channel, including one rejected *after* the fit in the
experiment, cannot simply be dropped. Refit with a common usable input
basis or choose another noise model.

If a recording uses the :ref:`OPM point approximation <configuration-opm-denoise>`,
the forward model uses its corrected sensor tags. A ``3024`` empty room
needs its **own** device evidence (for example, its matching MEG JSON).
The experiment's manufacturer is not copied to the room. Both must match
after validation; the room never chooses a separate AMM order.

MEGFlow reads the room's original file, not a separately cleaned output.
It reuses the experiment's pre-filter, spatial model, subsequent filtering
and resampling, reviewed ICA exclusions, and ``epochs.preproc``. AMM temporal
correlations are estimated on the room itself. Use only ``filter``,
``notch_filter`` and ``resample`` after HFC/AMM in this mode. There is no
separate room ICA fit or artifact-detection pass. Review the room's own
embedded bad channels and BAD annotations; use ``compute_raw_covariance``
for noise-specific rejection and time limits.
MEGFlow uses the room's numerical rank before regularization, not the
spectral shoulder used for same-recording noise epochs. Check
``opm.noise_rank`` and the shared rank in ``resolved-rank.json``
(see :ref:`opm-rank`).

**Assumed sensor noise.** This example uses MNE's defaults. To specify the
physical magnetometer noise standard deviation in tesla, set
``make_ad_hoc_cov.std.mag`` to a positive value inside ``covariance``.

.. code-block:: groovy

   params {
     megflow {
       datasets {
         OPM {
           covariance {
             noise_covariance_mode = "ad_hoc"
           }
         }
       }
     }
   }

The saved noise matrix is generally **not diagonal** after projection.
See :ref:`opm-rank` for the calculation and :ref:`outputs-opm` for checks.

Rank Policy
-----------

``rank_policy`` is a processing-level field and defaults to ``"auto"``. It is
resolved on the exact final experimental Raw or saved Epochs after bad-channel
exclusion. Outside :ref:`opm-noise`, for empirical ``epochs`` or ``raw`` noise covariance, the target is
first restricted to channels shared with the routed noise input. The resolved
rank dictionary is then the default for covariance estimation and source
reconstruction. It is written to ``resolved-rank.json`` and routed to source
imaging so all default consumers use the same explicit dictionary rather than
estimating rank again.

Outside :ref:`opm-source`, allowed values are ``"auto"`` (empirical target-data rank), ``"info"``,
``"full"``, an MNE rank dictionary such as ``[meg: 60]``, or ``null`` as an
alias for the default automatic policy. Function-level MNE ``rank`` keys and
the compatibility field ``source.LCMV.n_rank`` remain supported as explicit
overrides. See
:doc:`rank_covariance` for precedence, LCMV's two covariance matrices,
empty-room compatibility checks, and examples.

Covariance
----------

.. list-table::
   :header-rows: 1
   :widths: 34 18 48

   * - Field
     - Default
     - Meaning
   * - ``visualize``
     - ``true``
     - Writes covariance matrix and spectrum figures.
   * - ``noise_covariance_mode``
     - ``epochs``
     - Selects how noise covariance is supplied: ``epochs``, ``raw``,
       ``ad_hoc``, or ``none``. This field does not control LCMV data
       covariance.
   * - ``raw_covariance_task_id``
     - ``emptr``
     - Task entity used only for ``raw`` noise. This selects the original
       room FIF for OPM and an ICA-clean recording for ordinary MEG.
   * - ``event_time_shift_sec``
     - ``0.0``
     - Event correction for epoch-based covariance; normally matches epochs.
   * - ``compute_raw_covariance``
     - tmin 0, tmax null, method auto, mag reject 4e-12,
       reject annotations
     - MNE keyword arguments passed to ``mne.compute_raw_covariance``.
   * - ``events``
     - stim auto, shortest 1, minimum duration 0
     - MNE find-events arguments used for fallback event extraction in epoch
       covariance.
   * - ``epochs``
     - event 1, -0.2 to 0.0 s, mag picks
     - MNE Epochs arguments that define baseline epochs.
   * - ``covariance``
     - tmin null, tmax null
     - MNE keyword arguments passed to ``mne.compute_covariance``.
   * - ``make_ad_hoc_cov``
     - empty
     - MNE keyword arguments passed to ``mne.make_ad_hoc_cov`` in ``ad_hoc``
       mode. MEGFlow supplies ``info`` from the exact source target.

The four noise covariance modes have distinct input requirements:

.. list-table::
   :header-rows: 1
   :widths: 16 31 25 28

   * - Mode
     - Noise model
     - Event requirement
     - Noise output
   * - ``epochs``
     - Empirical baseline epochs made from the experimental analysis-ready Raw.
     - Uses the configured task events or resting fixed-length events.
     - ``bl-cov.fif``
   * - ``raw``
     - Empirical continuous recording paired through
       ``raw_covariance_task_id``.
     - None for covariance.
     - ``bl-cov.fif``
   * - ``ad_hoc``
     - MNE sensor variances from the target ``Info``; for OPM, from the
       physical inputs and then projected into the source channel space.
     - None.
     - ``noise-cov.fif``
   * - ``none``
     - No external or empirical noise covariance is computed; MEGFlow passes
       Python ``None`` and MNE applies its internal unit-noise assumption.
     - None.
     - No noise covariance FIF

The ``compute_raw_covariance`` and ``covariance`` maps are passed as kwargs to
their namesake MNE functions. MEGFlow adds the resolved ``rank`` from
``rank_policy`` unless that function-level map explicitly supplies ``rank``.
For epoch noise covariance, ``covariance.epochs`` follows the same direct
``mne.Epochs`` contract as ``epochs.epochs``. ``make_ad_hoc_cov.info`` and
``source.LCMV.make_lcmv.noise_cov`` are workflow-owned inputs and must not be
set in a project config.

Noise covariance and LCMV data covariance are independent roles. The
``noise_covariance_mode`` field controls only the former. The same covariance
process writes ``lcmv-data-cov.fif`` whenever the effective
``source.source_methods`` contains ``LCMV``, including in ``none`` mode. That
data covariance is computed from the exact final source Raw or saved Epochs.
Minimum-norm-only runs do not compute it. ``resolved-rank.json`` and
``covariance-metadata.json`` are written in every source run.

``none`` is unavailable after HFC/AMM. For ordinary MEG it requires
``source.source_methods = ["LCMV"]`` and one selected sensor type. For a system
that contains both magnetometers and gradiometers, set ``source.data_type`` to
``"mag"`` or ``"grad"``. If both types must be analyzed together, use
``ad_hoc`` or an empirical noise covariance. With ``none``, omitted
``source.LCMV.make_lcmv.weight_norm`` defaults to ``"nai"``; an explicit value
such as ``"unit-noise-gain-invariant"`` is preserved. With all other noise
modes, the omitted default remains ``"unit-noise-gain-invariant"``.

Thus, ``none`` means that MEGFlow does not estimate, create, save, or route a
noise-covariance object. It does not mean that MNE performs beamformer
preparation without any noise scale: MNE 1.8 substitutes a unit covariance
internally after receiving ``noise_cov=None``. This is distinct from ``ad_hoc``,
where MEGFlow explicitly calls ``mne.make_ad_hoc_cov`` and saves the resulting
sensor-type-aware covariance.

For **non-OPM** ``noise_covariance_mode: raw`` (OPM: see :ref:`opm-noise`), MEGFlow replaces
``task-<experimental>`` in the ICA-clean continuous filename with
``task-<raw_covariance_task_id>``. The paired task must have been imported and
processed through ICA. The task id may contain letters, numbers, and hyphens.
Pairing retains all other filename entities, so subject, session, run,
acquisition, and suffix must already describe the intended pair.

The paired clean file is a channel dependency, not a path guessed from an
output directory. Covariance therefore waits for the current run's noise record
even when task scheduling finishes the experiment first. A missing pair fails
the full source run instead of silently omitting it, and one noise recording may
serve multiple experimental tasks when their other entities match. A recording
identified as a raw-covariance reference is cleaned through ICA but is excluded
from its own epoch, covariance, forward, and source branches, even when its own
recording profile otherwise inherits epoch covariance. When ``epochs.preproc``
is not empty, the same operations are applied in memory to the paired noise
recording before raw covariance is computed.

Target and noise inputs are restricted to common good channels in target order.
With the default rank policy, rank is resolved from the target experimental
input. For raw noise, MEGFlow also checks that the empirical noise-input rank
can support that target rank. See :doc:`rank_covariance` for the complete
contract and the limitation of independently applied ICA projections.

**Worked examples:** :ref:`example-lcmv-covariance`,
:ref:`example-continuous-lcmv-no-noise`, and
:ref:`example-raw-covariance`.

BEM, Coregistration, Forward, and Source
----------------------------------------

.. list-table::
   :header-rows: 1
   :widths: 37 18 45

   * - Field
     - Default
     - Meaning
   * - ``bem.ico``
     - ``4``
     - BEM surface subdivision grade.
   * - ``bem.conductivity``
     - ``[0.3]``
     - Single-layer MEG BEM conductivity.
   * - ``coreg.visualize``
     - ``true``
     - Generates transform-alignment figures.
   * - ``coreg.omit_head_shape_points``
     - ``1`` mm
     - Distance used to omit headshape points before fitting.
   * - ``coreg.grow_hair``
     - ``0.0`` mm
     - Scalp expansion used by MNE coregistration.
   * - ``coreg.icp``
     - 200 iterations; fiducial/HSP/HPI weights from the Docker config
     - Initial MNE ICP fit.
   * - ``coreg.finetune_icp``
     - 200 iterations; HSP-only weight 10
     - Fine-tuning ICP fit.
   * - ``coreg.supplied_trans_file``
     - unset
     - Reuses a supplied transform instead of fitting a new one.
   * - ``forward.epoch_label``
     - ``wdonset``
     - Label used in forward output naming.
   * - ``forward.surface`` / ``forward.spacing``
     - ``white`` / ``ico4``
     - Cortical surface and source-space spacing.
   * - ``source.type``
     - ``epochs``
     - Source input mode: saved ``epochs`` or continuous analysis-ready
       ``raw``. Raw mode does not run epoching merely to obtain ``Info``.
   * - ``source.visualize``
     - ``true``
     - Generates source figures.
   * - ``source.source_methods``
     - ``["dSPM"]``
     - Any implemented inverse methods: MNE-family methods and/or ``LCMV``.
   * - ``source.data_type``
     - ``meg``
     - Channel type selected for evoked/source input.
   * - ``source.spacing`` / ``source.epoch_label``
     - ``ico4`` / ``wdonset``
     - Source-space spacing and output label.
   * - ``source.<method>.make_inverse_operator``
     - loose auto, depth 0.8, fixed auto
     - Passed to ``mne.minimum_norm.make_inverse_operator``.
       ``inverse_operator`` remains a compatible alias.
   * - ``source.<method>.apply_inverse``
     - lambda2 1/9, method dSPM, normal orientation
     - Passed to ``mne.minimum_norm.apply_inverse`` for epoched source data.
   * - ``source.<method>.apply_inverse_raw``
     - falls back to ``apply_inverse``; lambda2 defaults to 1/9
     - Passed to ``mne.minimum_norm.apply_inverse_raw`` for continuous source
       data. Use it for raw-only arguments such as ``start``, ``stop``, and
       ``buffer_size``.
   * - ``source.LCMV.data_covariance``
     - tmin 0.01, tmax 0.4, method auto
     - Passed to ``mne.compute_covariance`` for Epochs or
       ``mne.compute_raw_covariance`` for Raw. Used only when LCMV is selected.
       The shipped time limits are epoch-oriented; set ``tmin`` and ``tmax``
       explicitly for a continuous Raw analysis.
   * - ``source.LCMV.make_lcmv``
     - reg 0.05, pick_ori null; mode-dependent normalization
     - Passed to ``mne.beamformer.make_lcmv``. If ``weight_norm`` is omitted,
       the default is ``nai`` for no-noise mode and
       ``unit-noise-gain-invariant`` otherwise.
   * - ``source.LCMV.apply_lcmv`` / ``apply_lcmv_raw``
     - empty
     - Passed to the matching epoched or continuous MNE LCMV application
       function.
   * - ``source.LCMV.n_rank``
     - unset
     - Compatibility integer/string/dictionary override used after the
       corresponding function-level ``rank`` and before ``rank_policy``.
   * - ``source.visualization``
     - peak, both hemispheres, lateral view
     - Peak- or label/time-based visualization selection.

Coregistration is implemented with MNE
`Coregistration <https://mne.tools/stable/generated/mne.coreg.Coregistration.html>`_.
Source kwargs correspond to
`make_inverse_operator
<https://mne.tools/stable/generated/mne.minimum_norm.make_inverse_operator.html>`_
and `make_lcmv <https://mne.tools/stable/generated/mne.beamformer.make_lcmv.html>`_.
The complete rank precedence and conditional covariance behavior are described
in :doc:`rank_covariance`.

**Worked examples:** :ref:`example-full-meg` and
:ref:`example-lcmv-covariance`.

Continuous Raw Source Input
---------------------------

With ``source.type = "raw"``, MEGFlow does not create epochs. It starts from
the ICA-clean ``*_clean_raw.fif``, applies the optional operations in
``epochs.preproc``, and always materializes the exact downstream input at
``preprocessed/analysis_raw/<recording>/*_analysis-raw.fif``. The original
ICA-clean file is not modified. Even with ``epochs.preproc = []``, the output
is still written as an explicit, cacheable record of the continuous data used
by covariance, forward-model metadata, and source reconstruction.

With ``source.type = "epochs"``, source reconstruction instead consumes the
saved ``*-epo.fif``. It does not create the central
``preprocessed/analysis_raw/<recording>/`` directory merely for source
processing. If ``epochs.preproc`` is configured, its intermediate
``*_analysis-raw.fif`` is stored under
``preprocessed/epochs/<recording>/`` beside the epoch output; this is distinct
from the continuous Raw source artifact above.

MNE Parameter Passthrough Example
---------------------------------

The following representative settings use MNE argument names directly. MEGFlow
routes Raw/Epochs/events inputs, removes its own control fields, injects the
resolved default rank where appropriate, and forwards the remaining maps to the
named MNE functions. They may be placed in ``defaults``, a dataset profile, or
a recording profile. Maps are recursively merged across those levels.

.. code-block:: groovy

   params {
     megflow {
       defaults {
         // These maps use the keyword names of the corresponding MNE APIs.
         epochs = [
           event_source: "find_events",
           find_events: [stim_channel: "STI 014", shortest_event: 1],
           epochs: [
             event_id: 1, tmin: -0.2, tmax: 0.8, baseline: [null, 0.0],
             picks: "meg", preload: true, proj: false, decim: 2,
             reject: [mag: 4e-12], reject_tmin: -0.1, reject_tmax: 0.6,
             reject_by_annotation: true, event_repeated: "merge"
           ]
         ]

         covariance = [
           noise_covariance_mode: "epochs",
           epochs: [event_id: 1, tmin: -0.2, tmax: 0.0,
                    baseline: null, picks: "meg", preload: true],
           covariance: [
             keep_sample_mean: true, tmin: null, tmax: null,
             method: "empirical", cv: 3, n_jobs: 1
           ],
           compute_raw_covariance: [
             tmin: 0.0, tmax: null, tstep: 0.2,
             method: "empirical", reject_by_annotation: true, n_jobs: 1
           ]
         ]

         source = [
           type: "epochs",
           source_methods: ["dSPM", "LCMV"],
           dSPM: [
             make_inverse_operator: [
               loose: "auto", depth: 0.8, fixed: "auto", use_cps: true
             ],
             apply_inverse: [
               lambda2: 0.1111111111111111, method: "dSPM", pick_ori: "normal"
             ],
             apply_inverse_raw: [
               lambda2: 0.1111111111111111, method: "dSPM",
               start: null, stop: null, buffer_size: 1000
             ]
           ],
           LCMV: [
             data_covariance: [tmin: 0.01, tmax: 0.4, method: "empirical"],
             make_lcmv: [
               reg: 0.05, pick_ori: null,
               weight_norm: "unit-noise-gain-invariant", inversion: "matrix"
             ],
             apply_lcmv: [verbose: "INFO"],
             apply_lcmv_raw: [start: null, stop: null, verbose: "INFO"]
           ]
         ]
       }
     }
   }

These are API passthrough capabilities, not universal scientific defaults.
Filter bands, epoch windows, rejection limits, covariance intervals, inverse
orientation, and beamformer regularization must still be selected for the
dataset and hypothesis. MEGFlow 1.0.0 pins MNE 1.8.0; validate new kwargs against
that runtime even when consulting newer MNE stable documentation.

For an actual OSL-Ephys stage that is not part of the default recipe, see
:ref:`configuration-osl-passthrough`.

Report
------

.. list-table::
   :header-rows: 1
   :widths: 38 18 44

   * - Field
     - Docker default
     - Meaning
   * - ``bad_channel_threshold``
     - ``30``
     - Bad-channel count alarm.
   * - ``bad_segment_threshold``
     - ``50``
     - Bad-segment count alarm.
   * - ``coreg_mean_threshold``
     - ``5.0`` mm
     - Mean coregistration-distance alarm.
   * - ``coreg_max_threshold``
     - ``20.0`` mm
     - Maximum coregistration-distance alarm.
   * - ``epoch_reject_rate_threshold``
     - ``0.90``
     - Rejected-epoch fraction alarm.
   * - ``static_artifact_overview_duration``
     - ``200.0`` s
     - Time span represented by detailed artifact overview images.
   * - ``alert_missing_ecg_components``
     - ``true``
     - Warns when no ECG component is reported.
   * - ``alert_missing_eog_components``
     - ``true``
     - Warns when no EOG component is reported.
   * - ``static_task_log_mode``
     - ``all-command-log``
     - ``all-command-log``, ``failed``, or ``none`` controls packaged Nextflow
       task logs.

Source Visualization
--------------------

Source reconstruction figures use the maximal-activation peak by default. To
inspect a predefined response window, set ``source.visualization`` with a
time point and an anatomical ROI. MEGFlow selects the nearest source-estimate
sample at that time, restricts the search to matching FreeSurfer ``aparc``
labels, and saves figures with the selection name in the filename.

.. code-block:: groovy

   params {
     megflow {
       defaults {
         source {
           visualize = true
           epoch_label = "char_onset"
           source_methods = ["dSPM"]
           visualization {
             name = "temporal_124ms"
             mode = "label"
             roi = "temporal"
             time = 0.124
             hemi = "both"
           }
         }
       }
     }
   }

Common ROI aliases include ``temporal`` or ``auditory`` for temporal-lobe
responses and ``occipital`` or ``visual`` for occipital responses. ``hemi`` can
be ``lh``, ``rh``, or ``both``. Leaving ``visualization`` unset preserves the
default peak-based figure names. When ``views`` is omitted, MEGFlow selects a
``lateral``, ``medial``, or ``ventral`` view from the anatomical label of the
selected vertex so that its marker remains visible. Set ``views`` explicitly to
override this behavior.
