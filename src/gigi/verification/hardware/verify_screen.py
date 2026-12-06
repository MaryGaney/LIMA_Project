"""Standalone fullscreen diagnostic for the robot's display hardware.

This verification tool renders a simple robot face using Pygame primitives.
It exercises the display independently of the robot's motion, audio, and
conversation components: no robot controller or other hardware service is
required. Pygame and its SDL backend must be installed, and running the
diagnostic requires an accessible graphical display.

Importing this module does not initialize Pygame or open a window, so it is
safe to import in headless environments that have Pygame installed. Display
initialization occurs only when ``main()`` is called. The diagnostic uses the
first desktop reported by SDL and opens a fullscreen window at that desktop's
resolution; it does not select or configure a particular graphics device.

Drawing uses pixel coordinates with the origin at the top-left, positive x
to the right, and positive y downward. Eye positions and mouth width depend
on the desktop resolution, while most feature dimensions are fixed pixels.
This deliberately simple geometry makes the diagnostic easy to inspect but
does not guarantee that every feature fits on very small displays.

Controls:
    h: Happy mouth.
    s: Sad mouth.
    a: Angry emotion label.
    u: Surprised mouth.
    n: Neutral mouth.
    Space: Run the speaking animation.
    Escape or window close: Exit.

The normal animation loop is capped at 30 frames per second. Speaking runs
synchronously for 20 frames at 15 frames per second. Keyboard emotion labels
are passed to the mouth renderer only; eyebrow and tear options remain
available through ``draw_face()`` for direct use.

Run from a graphical session with::

    python -m gigi.verification.hardware.verify_screen
"""

import pygame
import sys
import random
from pygame.locals import *


# --- Display state and palette ---
# These placeholders keep imports free of SDL initialization and window creation.
# The display and timing objects are populated by _initialize_display().
screen_width: int = 0
screen_height: int = 0
screen: pygame.Surface | None = None
clock: pygame.time.Clock | None = None

# RGB colors: dark background, white eyes, black pupils, red mouth,
# brown eyebrows, and blue tears. No alpha blending is needed.
BACKGROUND_COLOR: tuple[int, int, int] = (30, 30, 30)
EYE_COLOR: tuple[int, int, int] = (255, 255, 255)
PUPIL_COLOR: tuple[int, int, int] = (0, 0, 0)
MOUTH_COLOR: tuple[int, int, int] = (200, 0, 0)
EYEBROW_COLOR: tuple[int, int, int] = (100, 50, 0)
TEAR_COLOR: tuple[int, int, int] = (0, 100, 255)


# --- Blink animation state ---
blink_counter: int = 0
blink_duration: int = 0
is_blinking: bool = False


# --- Display lifecycle ---
def _initialize_display() -> None:
    """Initialize Pygame and create the fullscreen diagnostic display.

    The first SDL desktop determines the window dimensions. A shared clock
    limits both the main animation loop and the synchronous speaking sequence.
    Blink state is reset so each diagnostic run starts with open eyes.

    Args:
        None.

    Returns:
        None.

    Raises:
        pygame.error: If SDL cannot initialize or create the display.
        RuntimeError: If SDL reports no desktop sizes.
    """
    global screen_width, screen_height, screen, clock
    global blink_counter, blink_duration, is_blinking

    pygame.init()
    desktop_sizes = pygame.display.get_desktop_sizes()
    if not desktop_sizes:
        raise RuntimeError("Pygame reported no desktop displays.")

    screen_width, screen_height = desktop_sizes[0]
    screen = pygame.display.set_mode(
        (screen_width, screen_height), pygame.FULLSCREEN
    )
    pygame.display.set_caption("Robot Face")
    clock = pygame.time.Clock()

    blink_counter = 0
    blink_duration = 0
    is_blinking = False


# --- Face rendering ---
def draw_face(
    mouth_shape: str = "neutral",
    eye_position: str = "center",
    eyebrow_angle: str = "normal",
    tears: bool = False,
    blinking: bool = False,
) -> None:
    """Draw a face on the initialized display without presenting the frame.

    Each call clears the surface to ``BACKGROUND_COLOR``. Eye centers are at
    one-third and two-thirds of the screen width, both one-third of the screen
    height. Open eyes are 240-by-150-pixel ellipses with 40-pixel-radius pupils;
    closed eyes are 240-by-20-pixel rectangles. Eyebrows use filled polygons
    for anger, arcs for surprise, and horizontal lines otherwise.

    The mouth starts approximately two-thirds down the screen and is one
    quarter of the screen width. Surprise uses a filled, 180-pixel-high ellipse.
    Other expressions use a 10-pixel-wide half-ellipse arc in a 200-pixel-high
    bounding box. Arc angles are in radians: happy uses 0 to approximately pi,
    while other labels use approximately pi to 2*pi. Optional tears are blue
    20-by-50-pixel ellipses beneath the eyes.

    Args:
        mouth_shape: Expression label. ``"happy"`` and ``"surprised"`` have
            distinct geometry; other labels use the default half-ellipse arc.
            ``"speaking"`` retains the original random height selection, which
            is not currently applied to the rendered mouth geometry.
        eye_position: ``"left"`` shifts pupils by +30 pixels along x,
            ``"right"`` by -30, and other values leave them centered. These
            historical labels are preserved rather than reinterpreted.
        eyebrow_angle: ``"angry"`` selects polygons, ``"surprised"`` selects
            arcs, and other values select horizontal lines.
        tears: Whether to draw blue tears beneath both eyes.
        blinking: Whether to draw closed-eye rectangles instead of open eyes.

    Returns:
        None. The surface is updated; the caller must call
        ``pygame.display.flip()`` to present it.

    Raises:
        RuntimeError: If the diagnostic display has not been initialized.
        pygame.error: If Pygame cannot draw to the display surface.

    Examples:
        After display initialization, render and present a surprised face::

            draw_face(mouth_shape="surprised", eyebrow_angle="surprised")
            pygame.display.flip()
    """
    if screen is None or not pygame.display.get_init():
        raise RuntimeError("The diagnostic display must be initialized first.")

    screen.fill(BACKGROUND_COLOR)

    # Eye centers scale with the desktop; feature sizes stay in fixed pixels.
    left_eye_x, left_eye_y = screen_width // 3, screen_height // 3
    right_eye_x, right_eye_y = 2 * screen_width // 3, screen_height // 3
    eye_width, eye_height = 240, 150
    pupil_radius = 40

    # Rectangles and ellipses take (left, top, width, height) bounding boxes.
    if blinking:
        pygame.draw.rect(
            screen, EYE_COLOR,
            (left_eye_x - eye_width // 2, left_eye_y, eye_width, 20),
        )
        pygame.draw.rect(
            screen, EYE_COLOR,
            (right_eye_x - eye_width // 2, right_eye_y, eye_width, 20),
        )
    else:
        pygame.draw.ellipse(
            screen, EYE_COLOR,
            (
                left_eye_x - eye_width // 2,
                left_eye_y - eye_height // 2,
                eye_width,
                eye_height,
            ),
        )
        pygame.draw.ellipse(
            screen, EYE_COLOR,
            (
                right_eye_x - eye_width // 2,
                right_eye_y - eye_height // 2,
                eye_width,
                eye_height,
            ),
        )

        # Preserve the original gaze-label mapping and horizontal displacement.
        pupil_offset = (
            30 if eye_position == "left"
            else (-30 if eye_position == "right" else 0)
        )
        pygame.draw.circle(
            screen, PUPIL_COLOR,
            (left_eye_x + pupil_offset, left_eye_y), pupil_radius,
        )
        pygame.draw.circle(
            screen, PUPIL_COLOR,
            (right_eye_x + pupil_offset, right_eye_y), pupil_radius,
        )

    # Angular, curved, and straight brows provide separate expression options.
    if eyebrow_angle == "angry":
        pygame.draw.polygon(
            screen, EYEBROW_COLOR,
            [
                (left_eye_x - 120, left_eye_y - 150),
                (left_eye_x + 50, left_eye_y - 140),
                (left_eye_x + 20, left_eye_y - 110),
            ],
        )
        pygame.draw.polygon(
            screen, EYEBROW_COLOR,
            [
                (right_eye_x - 50, right_eye_y - 140),
                (right_eye_x + 120, right_eye_y - 150),
                (right_eye_x + 80, right_eye_y - 110),
            ],
        )
    elif eyebrow_angle == "surprised":
        pygame.draw.arc(
            screen, EYEBROW_COLOR,
            (left_eye_x - 130, left_eye_y - 180, 150, 50),
            3.14, 6.28, 10,
        )
        pygame.draw.arc(
            screen, EYEBROW_COLOR,
            (right_eye_x - 20, right_eye_y - 180, 150, 50),
            3.14, 6.28, 10,
        )
    else:
        pygame.draw.line(
            screen, EYEBROW_COLOR,
            (left_eye_x - 120, left_eye_y - 150),
            (left_eye_x + 80, left_eye_y - 150), 10,
        )
        pygame.draw.line(
            screen, EYEBROW_COLOR,
            (right_eye_x - 80, right_eye_y - 150),
            (right_eye_x + 120, right_eye_y - 150), 10,
        )

    mouth_width = screen_width // 4
    # Retain the legacy height calculation and random-number consumption.
    # Rendering below still uses fixed bounding-box heights for all expressions.
    mouth_height = (
        60 if mouth_shape == "neutral"
        else (120 if mouth_shape == "happy" else -120)
    )
    mouth_y = screen_height // 1.5

    if mouth_shape == "speaking":
        mouth_height = random.choice([30, 60, 90])

    if mouth_shape == "surprised":
        pygame.draw.ellipse(
            screen, MOUTH_COLOR,
            (screen_width // 2 - mouth_width // 2, mouth_y, mouth_width, 180),
        )
    else:
        pygame.draw.arc(
            screen, MOUTH_COLOR,
            (screen_width // 2 - mouth_width // 2, mouth_y, mouth_width, 200),
            0 if mouth_shape == "happy" else 3.14,
            3.14 if mouth_shape == "happy" else 6.28,
            10,
        )

    if tears:
        pygame.draw.ellipse(
            screen, TEAR_COLOR,
            (left_eye_x - 40, left_eye_y + 100, 20, 50),
        )
        pygame.draw.ellipse(
            screen, TEAR_COLOR,
            (right_eye_x - 40, right_eye_y + 100, 20, 50),
        )


# --- Animation helpers ---
def blink() -> None:
    """Advance the frame-based blink state machine by one frame.

    While the eyes are open, each call has a 1% chance of starting a blink.
    A new blink selects a duration of 5 through 10 subsequent frame updates.
    While blinking, the counter advances until the selected duration is
    reached, then the eyes reopen. At the main loop's nominal 30 FPS, this
    produces a short closure lasting approximately 0.17 through 0.33 seconds.

    This helper only updates state; it neither draws nor waits. Calling it
    at another frame rate changes the timing in seconds.

    Args:
        None.

    Returns:
        None.

    Raises:
        None.
    """
    global is_blinking, blink_counter, blink_duration

    if not is_blinking and random.random() < 0.01:
        is_blinking = True
        blink_duration = random.randint(5, 10)
        blink_counter = 0
    elif is_blinking:
        blink_counter += 1
        if blink_counter >= blink_duration:
            is_blinking = False


def speak() -> None:
    """Run the original synchronous speaking sequence on the display.

    Draw and present 20 speaking frames, capped at 15 FPS (approximately
    1.33 seconds in total), then draw a neutral face without presenting it.
    The main loop subsequently redraws and presents the current emotion.

    The renderer samples speaking mouth heights but does not apply them to
    its fixed arc geometry, so this sequence currently does not visibly vary
    mouth opening. It does not synthesize audio, advance blinking, or process
    events; keyboard and close events are handled after the sequence returns.

    Args:
        None.

    Returns:
        None.

    Raises:
        RuntimeError: If the diagnostic display or clock is not initialized.
        pygame.error: If drawing or presenting a frame fails.
    """
    if screen is None or clock is None or not pygame.display.get_init():
        raise RuntimeError("The diagnostic display must be initialized first.")

    for _ in range(20):
        draw_face(mouth_shape="speaking")
        pygame.display.flip()
        clock.tick(15)
    draw_face(mouth_shape="neutral")


# --- Interactive diagnostic ---
def main() -> None:
    """Initialize and run the fullscreen screen verification diagnostic.

    Keyboard controls are h=happy, s=sad, a=angry, u=surprised, n=neutral,
    space=speak, and esc=exit. Window-close events also exit. Emotion labels
    affect only the mouth; eyebrows keep their default geometry and tears
    remain disabled. Each normal frame advances blinking, redraws the face,
    presents it, and caps the loop at 30 FPS. Speaking temporarily uses its
    own synchronous 15-FPS sequence.

    Pygame initialization is deferred until this function is called. Pygame
    resources are released on normal exit and when initialization or rendering
    raises an exception.

    Args:
        None.

    Returns:
        None. Normal interactive termination exits the process via
        ``sys.exit()``.

    Raises:
        SystemExit: On normal interactive termination.
        RuntimeError: If SDL reports no desktop sizes.
        pygame.error: If display initialization or rendering fails.

    Examples:
        Start the diagnostic in a graphical session::

            main()
    """
    try:
        _initialize_display()
        current_emotion = "neutral"
        running = True

        while running:
            for event in pygame.event.get():
                if event.type == QUIT or (
                    event.type == KEYDOWN and event.key == K_ESCAPE
                ):
                    running = False
                elif event.type == KEYDOWN:
                    if event.key == K_h:
                        current_emotion = "happy"
                    elif event.key == K_s:
                        current_emotion = "sad"
                    elif event.key == K_a:
                        current_emotion = "angry"
                    elif event.key == K_u:
                        current_emotion = "surprised"
                    elif event.key == K_SPACE:
                        speak()
                    elif event.key == K_n:
                        current_emotion = "neutral"

            blink()
            draw_face(mouth_shape=current_emotion, blinking=is_blinking)
            pygame.display.flip()
            # _initialize_display() creates the shared clock before this loop.
            assert clock is not None
            clock.tick(30)
    finally:
        pygame.quit()

    sys.exit()


if __name__ == "__main__":
    main()
