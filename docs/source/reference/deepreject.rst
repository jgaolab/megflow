DeepReject Artifact Detection
=============================

Overview
--------

DeepReject is the deep-learning-based artifact-detection branch used by
MEGFlow. The public configuration path is ``artifacts.deepreject``. The
compatibility class is still named ``DeepRejectPredictor``, but current
inference uses two independent final models rather than the earlier shared
two-head network:

* **BadChnNet** predicts bad channels for the whole recording.
* **BadSegNet** predicts bad time windows and converts them into MNE bad
  annotations.

Both models provide five bundled folds, and the default uses all five.
DeepReject results are merged with the enabled PyPREP, PSD, OSL, and MNE
detectors; they do not replace those detectors.

Execution Order
---------------

For each preprocessed recording, MEGFlow performs the following operations:

1. Select data MEG channels. Reference MEG, stimulus, ECG, EOG, EMG, and
   miscellaneous channels are excluded when ``pick_meg_only`` is true.
2. Resolve ``artifacts.deepreject.preproc`` and apply it to an isolated model
   input copy. The main Raw object and workflow FIF remain unchanged.
3. When ``run_bad_channels`` is true, run BadChnNet and combine the selected
   fold predictions into one bad-channel decision per channel.
4. When both models run, mask the BadChnNet channels in the recording passed to
   BadSegNet. If BadChnNet is disabled, BadSegNet receives the selected MEG
   channels without this model-derived mask.
5. When ``run_bad_segments`` is true, run BadSegNet, average the selected fold
   window probabilities, and convert the probability sequence to bad intervals
   with hysteresis and interval post-processing.
6. Merge the DeepReject bad channels and ``BAD_deepreject`` annotations with
   results from the other configured artifact detectors.
7. Write the merged bad-channel and bad-segment sidecars together with a
   ``deepreject_summary.json`` provenance record.

BadChnNet
---------

For channel :math:`i`, let :math:`p_{f,i}` be the predicted bad-channel
probability from fold :math:`f`. MEGFlow calculates the fold mean and standard
deviation:

.. math::

   \bar{p}_i = \frac{1}{F}\sum_{f=1}^{F}p_{f,i}, \qquad
   s_i = \sqrt{\frac{1}{F}\sum_{f=1}^{F}(p_{f,i}-\bar{p}_i)^2}.

The lower-confidence-bound score is

.. math::

   \operatorname{LCB}_i = \bar{p}_i - \lambda s_i,

where ``badchnnet_lambda_lcb`` is :math:`\lambda` and defaults to ``1.0``.
This penalizes channels whose predictions vary strongly across folds.

BadChnNet then derives a robust threshold separately for channel-name sensor
groups: Neuromag-style magnetometers, gradiometers, and a fallback group for
other naming schemes. A group receives its own threshold when it contains at
least ``badchnnet_min_type_channels`` channels. For LCB values :math:`x` in a
sensor group,

.. math::

   T = \max\left(T_{floor},\ \operatorname{median}(x)
       + z\,1.4826\,\operatorname{median}(|x-\operatorname{median}(x)|)\right).

A channel is bad when its LCB score is at least :math:`T`. Sensor types with too
few channels use the threshold computed from all channels. The default values
are ``floor=0.56``, ``z=3.0``, and ``min_type_channels=8``.

BadSegNet
---------

For time window :math:`t`, BadSegNet averages the artifact probabilities from
the selected folds:

.. math::

   p_t = \frac{1}{F}\sum_{f=1}^{F}p_{f,t}.

Hysteresis converts this probability sequence into intervals. A candidate
component consists of consecutive windows with :math:`p_t` at or above the low
threshold, and it is retained only if at least one window reaches the high
threshold. Candidate intervals separated by no more than
``badsegnet_merge_gap_sec`` are merged. Intervals shorter than
``badsegnet_min_duration_sec`` are removed unless their maximum probability
reaches ``badsegnet_short_keep_threshold``.

The bundled BadSegNet models use **complete, non-overlapping 2-second
windows**. The duration comes from the fold configuration, independently of
the workflow's resting-state epoch settings. For a 5-second input, the model
scores [0, 2) and [2, 4). It does not pad or score [4, 5). This last second
remains in the continuous recording and other detectors may still flag it.
An input shorter than one full window cannot be scored.

For example, with the default thresholds, scores of ``0.20, 0.91, 0.22``
mark the entire first 6 seconds. If five windows scoring ``0.05`` follow,
then one scoring ``0.94``, the 10-second gap is included in one
``BAD_deepreject`` annotation from 0 to 18 seconds. Six such gap windows
would leave two separate annotations. Threshold comparisons use the same
single precision as the model scores and include equality.

For sleep recordings, a long annotation does not establish that every window
scored highly or that the low-frequency activity is an artifact. Compare
the waveform with the :ref:`window scores <deepreject-window-scores>`.
Setting ``badsegnet_merge_gap_sec = 0.0`` disables gap merging but still
allows low-threshold extension.

Modes
-----

``mode`` changes BadSegNet post-processing only. It does not switch models,
change the input filter, or automatically select a mode from the MEG vendor.

.. list-table::
   :header-rows: 1
   :widths: 14 15 15 18 18 20

   * - Mode
     - High
     - Low
     - Merge gap
     - Minimum duration
     - Short keep
   * - ``default``
     - ``0.89``
     - ``0.18``
     - ``10.0 s``
     - ``0.0 s``
     - ``0.97``
   * - ``strict``
     - ``0.85``
     - ``0.15``
     - ``10.0 s``
     - ``0.0 s``
     - ``0.95``
   * - ``lenient``
     - ``0.99``
     - ``0.95``
     - ``0.0 s``
     - ``0.0 s``
     - ``1.0``

``strict`` generally marks more windows and retains weaker short intervals.
``lenient`` retains only very high-confidence components and does not bridge
gaps. Explicit low-level values such as
``badsegnet_hysteresis_high`` override the selected mode.

Configuration Fields
--------------------

Core controls
~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 31 18 18 33

   * - Field
     - Allowed values
     - Docker default
     - Meaning
   * - ``enabled``
     - boolean
     - ``true``
     - Enables the DeepReject branch.
   * - ``mode``
     - ``default``, ``strict``, ``lenient``
     - ``default``
     - Selects the BadSegNet post-processing preset.
   * - ``device``
     - ``cpu``, ``auto``, ``cuda``, ``cuda:N``, ``gpu``
     - ``cpu``
     - PyTorch inference device. ``auto`` uses CUDA when available.
   * - ``category``
     - ``auto``, ``rest``, ``task``, or model-supported text
     - ``auto``
     - Recording category. ``auto`` infers ``rest`` from names containing
       ``rest``, ``closedeye``, or ``openeye`` and otherwise uses ``task``.
   * - ``dataset``
     - string or null
     - inferred
     - Optional provenance label. The input parent directory is used when
       omitted.
   * - ``run_bad_channels``
     - boolean
     - ``true``
     - Runs BadChnNet.
   * - ``run_bad_segments``
     - boolean
     - ``true``
     - Runs BadSegNet. At least one ``run_bad_*`` field must be true.
   * - ``on_error``
     - ``warn`` or ``raise``
     - ``warn``
     - ``warn`` logs the failure and continues with the other detectors;
       ``raise`` also fails the artifact process. ``error`` and ``fail`` are
       accepted aliases for ``raise``.

Input controls
~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 31 18 18 33

   * - Field
     - Type
     - Default
     - Meaning
   * - ``pick_meg_only``
     - boolean
     - ``true``
     - Creates a temporary FIF containing data MEG channels only.
   * - ``pick_exclude_marked_bads``
     - boolean
     - ``false``
     - Excludes channels already present in ``raw.info['bads']`` from model
       input. With the default, the model can evaluate those channels again.
   * - ``keep_meg_only_input``
     - boolean
     - ``false``
     - Keeps the temporary model-input FIF for debugging.
   * - ``preproc``
     - operation list, ``false``, or ``off``
     - model-validated recipe below
     - Replaces the complete model-input recipe. Missing, null, or ``[]`` uses
       the built-in default; ``false`` or ``off`` disables it.

The explicit default recipe is:

.. code-block:: groovy

   params {
     megflow {
       defaults {
         artifacts {
           deepreject {
             preproc = [
               [filter: [l_freq: 1.0, h_freq: 100.0, method: "iir",
                         iir_params: [order: 5, ftype: "butter"]]],
               [notch_filter: [freqs: 50]],
               [resample: [sfreq: 250]]
             ]
           }
         }
       }
     }
   }

**Warning:** A custom recipe or disabled preprocessing departs from the
**model-validated default** and may change inference behavior. A non-empty
``preproc`` list replaces the whole recipe; it is not merged with the default.

DeepReject always applies an enabled recipe to a loaded copy and writes a
temporary prediction FIF, even when ``pick_meg_only`` is false. If a requested
frequency is not admissible at the source Nyquist rate but a later resample
target makes it admissible, resampling is performed first and the actual order
is recorded. Otherwise, only the inadmissible frequency part is skipped with a
reason. Upsampling runs normally, but it **cannot recreate unavailable source
information**. Narrow source bandwidth likewise does not stop inference and is
recorded as a source limitation.

``deepreject_summary.json`` records ``source_before``, ``recipe_source``, the
``resolved_recipe``, actual ``applied_steps``, ``model_input_after``, whether
the recipe matches the default, and ``source_limitations``. Each applied
resample also emits an INFO message stating that the main FIF is unchanged.

Inference and resource controls
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 36 18 16 30

   * - Field
     - Type
     - Default
     - Meaning
   * - ``folds``
     - integer list or comma-separated string
     - ``0,1,2,3,4``
     - Ensemble folds to use.
   * - ``fold_workers``
     - positive integer or ``auto``
     - ``auto``
     - Concurrent fold workers within one recording. ``auto`` shares the
       process CPU budget with ``cpu_threads``.
   * - ``cache_models``
     - boolean
     - ``true``
     - Keeps loaded fold models for repeated inference in the same process.
   * - ``cpu_threads``
     - positive integer or ``auto``
     - ``auto``
     - PyTorch CPU intra-operation threads per fold worker.
   * - ``cpu_interop_threads``
     - positive integer
     - ``1``
     - PyTorch CPU inter-operation threads. MEGFlow fixes this value at one
       for artifact detection.
   * - ``badsegnet_batch_size``
     - positive integer
     - ``32``
     - BadSegNet inference batch size.
   * - ``badsegnet_encoder_chunk_size``
     - positive integer or null
     - null
     - Optional encoder chunk size for memory-constrained runs.
   * - ``badsegnet_edge_k``
     - positive integer
     - ``6``
     - Number of graph neighbors used when constructing BadSegNet input.
   * - ``badchnnet_chunk_windows``
     - positive integer or null
     - model config
     - Number of windows in each BadChnNet recording chunk.
   * - ``badchnnet_chunk_stride``
     - positive integer or null
     - model config
     - Stride between BadChnNet chunks.
   * - ``badchnnet_min_chunk_windows``
     - positive integer or null
     - model config
     - Minimum number of windows retained in a final chunk.
   * - ``badchnnet_chunk_prob_aggregation``
     - ``mean`` or ``max``
     - ``mean``
     - Combines multiple chunk predictions for one channel within a fold.

The ``detect_artifacts`` process passes its assigned ``task.cpus`` into the
artifact runtime. Automatic allocation keeps
``fold_workers * cpu_threads <= task.cpus`` while using the available budget:
4 CPUs resolve to ``1 x 4``, 8 to ``2 x 4``, 16 to ``4 x 4``, and 20 to
``5 x 4``. Larger budgets can increase the threads available to each fold.
Explicit worker and thread values are treated as preferences and are reduced
when their product would exceed the process budget. This controls PyTorch
parallelism separately from the single-thread native-library environment used
by the outer artifact process.

Post-processing controls
~~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 38 18 44

   * - Field
     - Runtime default
     - Meaning
   * - ``badsegnet_hysteresis_high``
     - ``0.89``
     - Probability required to activate a candidate bad interval.
   * - ``badsegnet_hysteresis_low``
     - ``0.18``
     - Probability required to continue the candidate interval.
   * - ``badsegnet_merge_gap_sec``
     - ``10.0``
     - Maximum gap bridged between candidate intervals.
   * - ``badsegnet_min_duration_sec``
     - ``0.0``
     - Minimum interval duration after merging.
   * - ``badsegnet_short_keep_threshold``
     - ``0.97``
     - Maximum probability that allows a short interval to bypass minimum
       duration removal.
   * - ``badchnnet_lambda_lcb``
     - ``1.0``
     - Fold-uncertainty penalty in the LCB score.
   * - ``badchnnet_floor``
     - ``0.56``
     - Minimum bad-channel decision threshold.
   * - ``badchnnet_z``
     - ``3.0``
     - Robust MAD multiplier.
   * - ``badchnnet_min_type_channels``
     - ``8``
     - Minimum channels required for a sensor-type-specific threshold.

Common Configurations
---------------------

Use the calibrated defaults:

.. code-block:: groovy

   params {
     megflow {
       defaults {
         artifacts {
           deepreject {
             enabled = true
             mode = "default"
             device = "cpu"
           }
         }
       }
     }
   }

Use a conservative bad-segment policy for one dataset:

.. code-block:: groovy

   params {
     megflow {
       datasets {
         MEG_MASC_word {
           artifacts {
             meg_vendor = "kit"
             deepreject {
               mode = "lenient"
             }
           }
         }
       }
     }
   }

Change only one task within a dataset:

.. code-block:: groovy

   params {
     megflow {
       defaults {
         steps = "meg_artifacts"
       }
       datasets {
         ExampleStudy {
           recordings {
             movement_task {
               match {
                 task = "movement"
               }
               artifacts {
                 deepreject {
                   mode = "strict"
                 }
               }
             }
           }
         }
       }
     }
   }

Outputs and Interpretation
--------------------------

DeepReject contributes to these artifact outputs:

* ``*_bad_channels.txt``: merged final channel names from all enabled methods.
* ``*_bad_channels_description.json``: detector provenance for each final bad
  channel, including ``DeepReject BadChnNet`` when applicable.
* ``*_bad_segments.txt``: merged MNE annotations; DeepReject intervals use the
  description ``BAD_deepreject``.
* ``deepreject_summary.json``: selected folds, effective thresholds, input
  preprocessing, bad-channel probabilities, channel names, bad intervals, and
  runtime settings.
* ``check_imgs/artifact_mask_heatmap.jpg``: recording-wide bad-channel and
  bad-time mask generated even when detailed artifact images are disabled.

An annotation marks a time range as bad; it does not remove samples from the
continuous FIF. ICA and epoching decide whether to exclude marked samples. See
:ref:`bad-segment-marking` for downstream behavior.

.. _deepreject-window-scores:

Checking window scores and coverage
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Use ``deepreject_summary.json`` to distinguish **unscored** time from
**scored but not marked** time. All times below are relative to the start
of the model input, after any internal resampling.

* Check ``run_bad_segments`` first. If false, BadSegNet did not run:
  ``artifact_probs`` is empty and the full recording is unscored.
* ``artifact_probs`` contains one fold-averaged score per window, before
  thresholding or merging. For zero-based index ``i`` and
  ``d = artifact_window_duration_sec``, the window spans
  ``[i * d, (i + 1) * d)``. The list length is ``artifact_window_count``.
* ``artifact_scored_until_sec`` is the exclusive end of coverage.
  ``artifact_unscored_tail_sec`` is the remaining duration. Compare covered
  windows with ``bad_intervals`` for the final BadSegNet decision.

To compare a DeepReject interval with ``*_bad_segments.txt``, add
``annotation_onset_offset_sec`` to its onset. This is zero without
``orig_time`` and ``raw.first_time`` with a measurement date. Load the TXT
with ``raw.set_annotations(mne.read_annotations(path))`` without adding an
offset yourself. If an older run shifted undated annotations on a recording
with nonzero ``first_samp``, rerun detection in a fresh output directory.
Existing bad-segment files are reused, not automatically corrected.

Older summaries without window scores cannot identify why an interval grew.
For the bundled 2-second model, if BadSegNet ran (nonempty ``artifact_folds``),
multiply ``artifact_window_count`` by 2 seconds to estimate coverage. The
merged ``*_bad_segments.txt`` alone does not identify unscored time.
