Rank, Covariance, and Source Imaging
====================================

MEGFlow resolves one default rank from the final experimental recording and
uses it consistently for optional noise covariance, conditional LCMV data
covariance, and source reconstruction. This page describes that contract and
the advanced function-level overrides that remain available. For a fitted
HFC/AMM model, the :ref:`OPM contract <opm-rank>` below takes precedence.

Processing Contract
-------------------

The source branch uses the following order:

.. code-block:: text

   exact analysis-ready Raw or saved Epochs selected by source.type
       -> select source.data_type and exclude bad channels
       -> for empirical noise: intersect target and noise channels in target order
       -> resolve the target rank
       -> write resolved-rank.json and covariance-metadata.json
       -> compute, synthesize, or omit noise covariance according to its mode
       -> compute lcmv-data-cov.fif only when LCMV is requested
       -> match the forward model to the same target sensors
       -> validate covariance, forward, rank, and source channel contracts
       -> run minimum norm and/or LCMV

For ``source.type = "epochs"``, the target is the exact ``*-epo.fif`` written
by the epoch process. Rejection, interpolation, and optional analysis
preprocessing are therefore retained. MEGFlow does not recreate source epochs
inside the covariance or source process. For ``source.type = "raw"``, the
workflow writes a separate analysis-ready Raw after applying ``epochs.preproc``
when configured. Covariance, forward modeling, and source reconstruction all
consume that same file; the epoch process and event extraction are not run just
to obtain its ``Info``.

.. _opm-rank:

OPM spatial model and whitening rank
------------------------------------

Only records processed with :ref:`configuration-opm-denoise` use this rule.
Let ``P`` be the saved ``Pin``, ``L`` the physical lead field on all
``good_ch_names`` from the spatial fit, and ``S`` the ordered selection of
channels retained for the inverse. The saved lead field is **S P L**.
For example, if two sensors are excluded after a 304-channel fit, multiply
the 302 selected **rows** of the 304 × 304 operator by all 304 rows of the
physical lead field. Deleting two columns of ``P`` would lose contributions
already mixed into the other channels. The original coil geometry is used;
the AMM fitting rotation is not a new device-to-head transform.

In ``epochs`` mode noise epochs come from the same analysis-ready recording. LCMV uses its
own data window. These samples have **already been projected**: MEGFlow
does not apply ``Pin`` again. It removes the already active OPM SSP metadata
on the analysis instance before epoching. When post-QC excludes a fitted
sensor, it does the same on the ICA fitting instance. This prevents MNE
from recomputing a different projector on the remaining sensors. The
original preprocessing FIF is not modified. This is a fixed spatial correction only: windowed
AMM temporal removal and ICA cleaning remain in the samples, not in ``P``.

Two other :ref:`OPM noise choices <opm-noise>` share the same output basis:

* **Independent room** (``raw``): align the original sensors to
  ``good_ch_names``, apply the experiment's filters and fixed ``P``, recompute
  any AMM temporal rejection on the room, and reuse the experimental ICA
  solution and exclusions. Select rows in target order only afterwards.
  Estimate the noise covariance on these samples. Do **not** project this
  covariance again or use a spatial model independently fitted to the room.
* **Ad hoc** (``ad_hoc``): let ``D`` be the diagonal matrix of MNE sensor
  variances on **all** fitted inputs. With ``A = S P``, the noise covariance is
  ``A D Aᵀ``. It models the fixed spatial transform, not temporal cleaning
  or ICA. Its rank bound is the row rank of ``A``; no empirical noise window
  is estimated.

For ``rank_policy = "auto"``, the shared rank is bounded by:

* the numerical row rank of ``S P``;
* the estimated effective rank of the empirical noise window, when present;
* the estimated effective rank of the LCMV data window, or the empirical
  target rank for minimum-norm-only runs.

Window estimates use the square roots of empirical covariance singular
values before regularization, with a relative precision floor of 1e-6.
For **independent empty-room noise**, MEGFlow counts the directions above
this floor. A dominant environmental component can create a large gap at
the top of the spectrum without eliminating the remaining directions.
For same-recording noise epochs and the LCMV data window, a gated spectral
shoulder selects a lower dimension when there is a clear drop (ratio 3);
otherwise the numerical rank is used. Inspect the covariance spectra.
An explicit ``[mag: N]`` or ``[meg: N]`` must be positive and within the
shared limit. Do not set ``"full"``, ``"info"`` or conflicting function-level
rank overrides for OPM. See :ref:`opm-source` for configuration.

Default Rank Policy
-------------------

Set ``rank_policy`` at the defaults, dataset, or recording level. The default
is ``"auto"``.

.. list-table::
   :header-rows: 1
   :widths: 22 26 52

   * - Value
     - Resolution
     - When to use it
   * - ``"auto"``
     - Calls ``mne.compute_rank(target, rank=None)`` after final channel
       restriction and passes the resulting dictionary downstream.
     - Recommended default. It can reflect numerical rank loss after ICA or
       epoch interpolation even when that loss is not represented by an MNE
       projector in ``Info``.
   * - ``"info"``
     - Calls ``mne.compute_rank(target, rank="info")`` and shares the resolved
       dictionary.
     - Use when the rank encoded by projectors and Maxwell/SSS metadata is the
       intended model. It may not represent rank loss from directly applied
       ICA or interpolation.
   * - ``"full"``
     - Resolves the full channel-space rank.
     - Advanced use when no rank reduction should be modeled.
   * - dictionary
     - Uses an explicit MNE rank dictionary, for example ``[meg: 60]``.
     - Use only when a validated rank is known for that dataset or recording.
   * - ``null``
     - Treated as the MEGFlow default ``"auto"`` at policy level.
     - Useful when clearing an inherited dataset policy.

.. warning::

   Numerical rank estimates depend on the singular-value tolerance and data
   precision. Saving rank-reduced data as single-precision FIF can introduce
   rounding errors that inflate the rank estimated with the default tolerance.
   If the estimated rank exceeds the rank indicated by Maxwell/SSS metadata,
   inspect the target recording before interpreting source results. Use
   ``"info"`` only when its metadata describe the intended rank; directly
   applied ICA and interpolation may reduce rank further. Otherwise, set a
   validated rank dictionary for the affected dataset or recording. Do not
   reuse one recording's rank for an entire corpus without verification.

Example:

.. code-block:: groovy

   params {
     megflow {
       defaults {
         rank_policy = "auto"
       }
       datasets {
         MyDataset {
           recordings {
             known_sss_rank {
               match {
                 task = "auditory"
                 run = "01"
               }
               rank_policy = [meg: 60]
             }
           }
         }
       }
     }
   }

The rank describes the linear sensor subspace used by the analysis. Noise and
data covariance are different statistical matrices, but they use the same
default target rank. MEGFlow does not infer the source rank from a regularized
covariance matrix.

Covariance Roles
----------------

``compute_covariance.py`` owns both covariance roles. Noise covariance models
background sensor noise; LCMV data covariance models the analyzed signal
window. They are different matrices and are controlled independently.

``covariance.noise_covariance_mode`` selects the noise model:

.. list-table::
   :header-rows: 1
   :widths: 15 39 24 22

   * - Mode
     - Behavior
     - External dependency
     - Noise output
   * - ``epochs``
     - Computes empirical covariance from configured baseline epochs.
     - Events or resting fixed-length event settings.
     - ``bl-cov.fif``
   * - ``raw``
     - Computes empirical covariance from a paired continuous noise recording.
     - ``raw_covariance_task_id`` clean Raw (original room FIF for OPM).
     - ``bl-cov.fif``
   * - ``ad_hoc``
     - Calls ``mne.make_ad_hoc_cov`` on the target, or on all physical
       OPM inputs followed by spatial projection.
     - None.
     - ``noise-cov.fif``
   * - ``none``
     - Passes Python ``None`` as ``noise_cov`` to LCMV.
     - None.
     - None

The covariance task emits the following artifacts for each experimental
recording:

.. list-table::
   :header-rows: 1
   :widths: 28 22 50

   * - Output
     - Required for
     - Input
   * - ``bl-cov.fif``
     - ``epochs`` or ``raw`` noise modes
     - Baseline epochs or the paired continuous noise recording.
   * - ``noise-cov.fif``
     - ``ad_hoc`` noise mode
     - The selected target ``Info``, or the fitted OPM sensor basis and operator.
   * - ``lcmv-data-cov.fif``
     - LCMV only
     - The exact final experimental Raw or saved Epochs selected by
       ``source.type`` and the window in ``source.LCMV.data_covariance``.
   * - ``resolved-rank.json``
     - All source methods
     - The explicit target-rank dictionary, ordered common-channel list, and
       source mode resolved by the covariance task.
   * - ``covariance-metadata.json``
     - All source methods
     - Selected mode and the exact covariance/rank outputs expected by routing
       and static reports.

A dSPM/MNE/sLORETA/eLORETA-only run does not compute or route an LCMV data
covariance. If ``LCMV`` is included in ``source_methods``, a missing or empty
data-covariance file is a deterministic error before the beamformer runs.
Every source run consumes ``resolved-rank.json``; it does not estimate a second
default rank. The source task verifies that its aligned channels exactly match
the ordered channel list in that file before passing the stored dictionary to
MNE. The Nextflow workflow always routes this artifact.

The shipped LCMV data-covariance time limits (0.01 to 0.4 seconds) target the
default epoched analysis. A continuous Raw configuration should always state
its intended ``tmin`` and ``tmax``. Use ``0.0`` and ``null`` to estimate one
covariance over the full usable recording, or select validated windows when the
recording is nonstationary.

Minimum-norm methods and OPM require noise covariance, so ``none`` is valid only for non-OPM data
when ``source.source_methods`` is exactly ``["LCMV"]``. The LCMV data
covariance remains required in this mode. Because MNE cannot combine sensor
types without a noise covariance for whitening, the selected source input must
contain one sensor type. On MEGIN data, set ``source.data_type`` to ``"mag"``
or ``"grad"``; use ``ad_hoc`` when both should remain selected.

If ``source.LCMV.make_lcmv.weight_norm`` is omitted, MEGFlow uses ``"nai"``
with ``none`` and preserves the existing ``"unit-noise-gain-invariant"``
default with the other modes. Explicit MNE values are never replaced, so
``weight_norm = "unit-noise-gain-invariant"`` remains available in ``none``
mode for a single selected sensor type.

Here ``none`` means no external covariance object or noise-covariance output.
MEGFlow passes ``noise_cov=None`` exactly as configured; MNE 1.8 then constructs
an internal unit covariance for beamformer preparation. This unit-noise
assumption is why the mode is restricted to one sensor type and why its output
must not be interpreted as empirically noise calibrated. In contrast,
``ad_hoc`` creates and saves an explicit sensor-type-aware covariance before
the source task.

With ``covariance.visualize = true``, ad hoc noise covariance is displayed as a
matrix (diagonal for ordinary MEG, projected for OPM) in ``noise_cov.png``,
with a spectrum of square-root singular
values in sensor units in ``noise_cov_spectra.png``. These plots describe the
assumed noise model, not measured noise. MEGFlow expands a copy of the diagonal
representation for plotting; ``noise-cov.fif`` and the covariance used by source
reconstruction retain the original representation and values. LCMV data-covariance diagnostics
are generated separately as ``lcmv_data_cov.png`` and
``lcmv_data_cov_spectra.png``.

Before source reconstruction, MEGFlow converts non-native byte order in the
in-memory noise and data covariance arrays to the host's native byte order.
This handles diagonal FIF covariances that MNE 1.8 reads as big-endian arrays
but cannot pass directly to its whitening eigensolver. The conversion preserves
numeric values, precision, channel order, and diagonal/full representation;
it does not rewrite the covariance FIF files or change the rank policy. No
additional configuration is required. Older builds may fail with an
``AssertionError`` in ``mne.utils.linalg._get_evd`` during LCMV or minimum-norm
whitening; update the running code/image and resume rather than disabling
visualization or changing the inverse-model parameters.

MNE 1.8's batched ``max-power`` orientation solver can return complex-typed
arrays even when every selected orientation and filter weight has an exactly
zero imaginary part. Without normalization, this type propagates to the source
estimate and STC saving fails with ``Cannot save complex-valued STC data``.
MEGFlow checks the LCMV weights and selected orientations before applying the
filters to Raw or evoked data. It converts them to real arrays only when every
imaginary value is exactly zero, preserving the values and precision. Nonzero
imaginary values (including tiny ones), NaNs, or infinities stop source imaging
with a diagnostic; they are not silently discarded or saved as HDF5. No change
to ``pick_ori``, ``weight_norm``, ``reg``, or ``rank_policy`` is required for the
zero-imaginary case. Successful saving is not a validation of the rank choice
or of the preceding artifact/ICA decisions.

See :ref:`example-continuous-lcmv-no-noise` for a complete trigger-free Raw
configuration and :ref:`example-raw-covariance` for empty-room pairing.

``resolved-rank.json`` is a generated internal derivative, not another user
setting. Do not edit or route it manually in a normal workflow; change
``rank_policy`` or an explicit function-level override and let Nextflow rebuild
the affected covariance/source lineage.

.. code-block:: groovy

   params {
     megflow {
       defaults {
         source {
           source_methods = ["dSPM", "LCMV"]
           type = "epochs"
           data_type = "meg"
           LCMV {
             data_covariance {
               tmin = 0.01
               tmax = 0.40
               method = "auto"
             }
             make_lcmv {
               reg = 0.05
               pick_ori = null
               weight_norm = "unit-noise-gain-invariant"
             }
           }
         }
       }
     }
   }

The ``data_covariance`` map is passed to ``mne.compute_covariance`` for Epochs
or ``mne.compute_raw_covariance`` for Raw. ``make_lcmv`` is passed separately
to ``mne.beamformer.make_lcmv``.

Function-Level Rank Settings
----------------------------

Each covariance or source-imaging function can use its standard MNE ``rank``
argument. When set, this function-level value takes precedence over the shared
``rank_policy``; otherwise, MEGFlow supplies the resolved target rank.

.. list-table::
   :header-rows: 1
   :widths: 34 40 26

   * - Consumer
     - Function-level setting
     - Default
   * - Raw noise covariance
     - ``covariance.compute_raw_covariance.rank``
     - ``rank_policy``
   * - Epoch noise covariance
     - ``covariance.covariance.rank``
     - ``rank_policy``
   * - LCMV data covariance
     - ``source.LCMV.data_covariance.rank``
     - ``rank_policy``
   * - LCMV solver
     - ``source.LCMV.make_lcmv.rank``
     - ``rank_policy``
   * - Minimum-norm inverse
     - ``source.<method>.inverse_operator.rank``
     - ``rank_policy``

An explicit function-level ``rank: null`` is preserved and asks that MNE
function to perform its own local automatic rank handling. It does not mean
the same thing as a top-level null policy. Integers are rejected in direct MNE
``rank`` fields; use a dictionary instead.

Function-level settings can intentionally make consumers use different ranks,
so use them only when that distinction has been validated for the analysis.
MNE may reject inconsistent data/noise covariance ranks during LCMV
construction.

Raw and Empty-Room Noise
------------------------

For ``covariance.noise_covariance_mode = "raw"``, pairing uses
``covariance.raw_covariance_task_id``. MEGFlow replaces only the experimental
file's ``task-...`` entity and requires all other recording entities to match.
The current-run noise output is a channel dependency, so scheduling cannot
silently select an old file from a previous run.

For HFC/AMM use :ref:`opm-noise`: the original room is routed directly to
each experiment and must cover the full fitted basis. The following
common-channel and independent ICA rules apply to **non-OPM** data only.

The experimental and noise inputs are restricted to their common good channels
in experimental-channel order. The default rank is resolved from the
experimental input, not from the empty-room covariance. MEGFlow also verifies
that the empirical rank of the routed raw noise input is at least the target
rank; otherwise it stops with a message to inspect channel matching,
preprocessing, and ICA exclusions.

This check does not prove that independently applied ICA operators span the
same linear subspace. Equal channel names and equal rank values are necessary
compatibility checks, not evidence that two different ICA decompositions are
the same projection. Studies that require an identical explicit projection
must design and validate that preprocessing policy separately.

Routing and Failure Checks
--------------------------

Before source reconstruction, MEGFlow verifies all of the following:

* dataset and recording identity match across forward and covariance branches;
* effective configurations and clean-input lineage match;
* covariance was computed from the exact Raw/Epochs hash expected by
  ``source.type``;
* the routed rank artifact hash is part of source cache lineage, and its
  channel order matches the aligned source input;
* any routed noise covariance and the LCMV data covariance match the target
  channel names and order;
* every covariance channel exists in the source data and forward solution;
* ``lcmv-data-cov.fif`` exists only as a required input when LCMV is enabled.

Configuration, routing, channel-contract, and missing-output failures use a
non-retryable error path even in lenient mode. Resource-related failures retain
the configured retry behavior.

See the MNE documentation for `compute_rank
<https://mne.tools/stable/generated/mne.compute_rank.html>`_,
`compute_raw_covariance
<https://mne.tools/stable/generated/mne.compute_raw_covariance.html>`_,
`compute_covariance
<https://mne.tools/stable/generated/mne.compute_covariance.html>`_,
`make_ad_hoc_cov
<https://mne.tools/stable/generated/mne.make_ad_hoc_cov.html>`_,
`make_inverse_operator
<https://mne.tools/stable/generated/mne.minimum_norm.make_inverse_operator.html>`_,
and `make_lcmv
<https://mne.tools/stable/generated/mne.beamformer.make_lcmv.html>`_.
