"""
AI and perception verification tools for the Gigi robot framework.

This package groups diagnostic scripts used to verify neural-model components
before exercising them as part of the complete robot. These checks help isolate
model, runtime, device-access, and integration problems in on-device and local
edge deployments.

Verification areas
------------------
The scripts cover complementary layers of the AI and perception stack:

* ``verify_llm``: Verifies large-language-model inference, helping establish
  whether the configured language-model backend is usable.
* ``verify_stt``: Verifies speech-to-text processing, connecting audio input to
  the robot's language-understanding pipeline.
* ``verify_tts``: Verifies text-to-speech processing, connecting generated text
  to the robot's spoken-output pipeline.
* ``verify_voice``: Verifies the voice interaction path, complementing the
  individual speech recognition and synthesis checks.
* ``verify_face``: Verifies face perception, helping establish whether visual
  input can be processed by the configured face-model pipeline.
* ``verify_follow_face``: Verifies the integration between face perception and
  the robot's face-following behavior.
* ``npu_debug``: Provides diagnostics for neural processing unit (NPU)
  acceleration, helping distinguish accelerator configuration problems from
  model or application problems.

Dependencies and hardware boundaries
-----------------------------------
Individual scripts may require model assets, inference runtimes, configured
local services, or device-specific drivers. Speech checks may involve audio
input and output devices; visual checks may involve a camera; face-following
checks may interact with motion hardware. NPU diagnostics depend on the
accelerator and its supporting software. Exact prerequisites, command-line
options, and hardware behavior are defined by each script rather than by this
package initializer. Consult those scripts before running checks on a robot,
particularly checks that may produce audio output or trigger movement.

Design rationale
----------------
Verification is separated from normal robot operation so that developers can
investigate a component without starting the entire application. Component
checks establish basic readiness, while integration checks help investigate
failures at the boundaries between perception, inference, and robot behavior.

This initializer intentionally contains documentation only. Importing
``gigi.verification.ai`` does not import the verification scripts, load models,
initialize inference runtimes, open devices, or start verification tasks.
Keeping the package inert avoids imposing optional AI dependencies or hardware
side effects on callers that only need to discover the package.

Examples
--------
Import the package without running a verification script::

    import gigi.verification.ai

To perform a check, consult the relevant script for its supported invocation,
configuration requirements, and device-safety precautions.
"""
