"""
Optional Rockchip RK3588 NPU inference support for the robot framework.

The Orange Pi 5 Pro uses the Rockchip RK3588, whose tri-core Neural Processing
Unit (NPU) provides up to 6 TOPS of aggregate inference throughput. This module
wraps the RKNNLite Python runtime so robot components can load compiled RKNN
models and execute inference without depending directly on the vendor API.
Core selection and scheduling are left to RKNNLite's runtime defaults; this
wrapper does not explicitly allocate or distribute work across the three cores.

Hardware execution requires a compatible RKNNLite installation, Rockchip NPU
drivers, and a compiled ``.rknn`` model compatible with the device and runtime.
NumPy is required on both robot and host platforms for tensor representation.
The ``IS_ROBOT`` configuration flag gates hardware initialization, and RKNNLite
is imported lazily so host simulations do not require the vendor package.

Model initialization has two stages: ``load_rknn`` reads the compiled model,
then ``init_runtime`` initializes the execution environment. The runner becomes
available only when both operations return a successful status code. Missing
models, failed runtime initialization, and inference exceptions are logged
rather than preventing the caller from continuing.

Inputs are lists of NumPy arrays whose shapes, dtypes, layouts, and preprocessing
must match the compiled model. This wrapper forwards them unchanged; it does not
resize images, normalize values, quantize tensors, or validate model metadata.

On host platforms, or when hardware initialization fails, ``inference`` returns
``None``. This sentinel allows callers to select their own CPU or simulation
fallback; this module does not implement CPU inference. Call ``release``
explicitly when finished, because destructor-based cleanup is only best effort.
"""

# --- Imports and module logging ---

import logging
import threading
from pathlib import Path
from typing import Optional, Any, List

import numpy as np

from gigi.core.config import IS_ROBOT

logger = logging.getLogger(__name__)


# --- RKNNLite runtime wrapper ---


class RKNNModelRunner:
    """Manage a compiled RKNN model and its optional hardware runtime.

    Initialization attempts hardware loading only when the model path exists
    and ``IS_ROBOT`` is true. Runtime failures leave the runner unavailable,
    allowing existing call sites to continue in simulation or use a separate
    fallback implementation.

    Args:
        model_path: Path to a compiled RKNN model. Values accepted by
            ``pathlib.Path`` are also supported at runtime.

    Attributes:
        model_path (Path): Filesystem location of the compiled model.
        rknn (Optional[Any]): RKNNLite instance, or ``None`` if no instance has
            been created or resources have been released. An instance may exist
            even if loading or runtime initialization failed.
        is_available (bool): Whether loading and runtime initialization both
            completed successfully.

    Examples:
        >>> runner = RKNNModelRunner(Path("models/detector.rknn"))
        >>> try:
        ...     # Replace this tensor with the model's required input format.
        ...     tensor = np.zeros((1, 224, 224, 3), dtype=np.uint8)
        ...     outputs = runner.inference([tensor])
        ...     if outputs is None:
        ...         pass  # Invoke an application-specific fallback here.
        ... finally:
        ...     runner.release()
    """

    # --- Initialization ---

    def __init__(self, model_path: Path):
        """Resolve the model path and attempt to initialize the NPU runtime.

        RKNNLite is imported only on robot platforms with an existing model
        path. Nonzero vendor status codes and vendor initialization exceptions
        are logged and leave ``is_available`` false.

        Args:
            model_path: Path to the compiled RKNN model.

        Returns:
            None.

        Raises:
            TypeError: If ``model_path`` cannot be converted to a ``Path``.
            OSError: If checking model-path existence raises a filesystem error
                that ``Path.exists`` does not suppress.
        """
        self._lock = threading.Lock()
        self.rknn: Optional[Any] = None
        self.is_available: bool = False
        self.model_path: Path = Path(model_path)

        if not self.model_path.exists():
            logger.warning(f"RKNN model file not found: {self.model_path}")
            return

        if IS_ROBOT:
            try:
                # Keep the vendor dependency optional for host simulations.
                name_to_level = logging._nameToLevel.copy()
                level_to_name = logging._levelToName.copy()
                try:
                    from rknnlite.api import RKNNLite
                finally:
                    logging._nameToLevel.clear()
                    logging._nameToLevel.update(name_to_level)
                    logging._levelToName.clear()
                    logging._levelToName.update(level_to_name)

                self.rknn = RKNNLite()

                # Loading the compiled graph does not yet initialize execution.
                ret = self.rknn.load_rknn(str(self.model_path))
                if ret != 0:
                    self.release()
                    logger.error(f"Failed to load RKNN model {self.model_path} (code {ret})")
                    return

                # Use vendor defaults for device/core selection.
                ret = self.rknn.init_runtime()
                if ret != 0:
                    self.release()
                    logger.error(f"Failed to init RKNN runtime for {self.model_path} (code {ret})")
                    return

                # Publish availability only after both vendor operations succeed.
                self.is_available = True
                logger.info(f"Successfully loaded RKNN model on NPU: {self.model_path.name}")
            except Exception as e:
                self.release()
                logger.warning(f"Could not initialize RKNNLite on this platform: {e}")
        else:
            logger.debug(f"NPU runtime not active in host simulation for {self.model_path.name}")

    # --- Public inference API ---

    def inference(self, inputs: List[np.ndarray]) -> Optional[List[np.ndarray]]:
        """Run inference using model-specific NumPy input tensors.

        Arrays are passed directly to RKNNLite in the supplied order. Callers
        are responsible for matching the model's input count, tensor shapes,
        dtypes, channel layout, and preprocessing requirements. No conversion
        or validation is performed here.

        Args:
            inputs: Input tensors in the order expected by the compiled model.

        Returns:
            The output tensor list returned by RKNNLite, or ``None`` if the
            runner is unavailable or the runtime raises an exception. A runtime
            return value of ``None`` is also forwarded unchanged.

        Raises:
            None: Exceptions from the runtime inference call are logged and
                converted to ``None``.
        """
        with self._lock:
            if not self.is_available or self.rknn is None:
                return None
            try:
                return self.rknn.inference(inputs=inputs)
            except Exception as e:
                logger.error(f"Error during RKNN inference: {e}")
                return None

    # --- Resource lifecycle ---

    def release(self) -> None:
        """Release runtime resources and disable subsequent hardware inference.

        Repeated calls are safe. If a runtime instance exists, vendor cleanup
        is attempted even when model initialization did not complete. Cleanup
        exceptions are suppressed, and the instance reference is cleared.

        Args:
            None.

        Returns:
            None.

        Raises:
            None: Exceptions from vendor resource cleanup are suppressed.
        """
        with self._lock:
            if self.rknn is not None:
                try:
                    self.rknn.release()
                except Exception:
                    # Cleanup must not mask an application error during shutdown.
                    pass
                self.rknn = None
            self.is_available = False

    def __del__(self) -> None:
        """Attempt resource cleanup when the runner is finalized.

        Finalization timing is controlled by Python and is not guaranteed at
        interpreter shutdown. Prefer explicit ``release`` calls, typically in
        a ``finally`` block, for predictable resource management.

        Args:
            None.

        Returns:
            None.

        Raises:
            None during normal lifecycle cleanup: Vendor cleanup exceptions
                are suppressed by ``release``.
        """
        self.release()
