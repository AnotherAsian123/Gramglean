/**
 * Damped spring, tuned the way Apple's SwiftUI / UIKit springs are:
 * a perceptual `duration` (seconds; roughly when the motion looks done)
 * and a `bounce` (0 = no overshoot, 0.15 = a small, lively settle).
 * mass = 1, stiffness = (2π / duration)², damping = 4π (1 − bounce) / duration.
 *
 * Springs (unlike fixed-duration easing) can be retargeted mid-flight and
 * accept a starting velocity, so a flick or a second key press carries on
 * smoothly instead of restarting the motion.
 */
export interface SpringConfig {
  duration: number;
  bounce: number;
}

export interface SpringState {
  x: number;
  v: number;
}

const MAX_STEP = 1 / 240; // integrate in ≤ 4 ms slices: stable at any frame rate

export function stepSpring(
  state: SpringState,
  target: number,
  dt: number,
  { duration, bounce }: SpringConfig,
): SpringState {
  const stiffness = (2 * Math.PI / duration) ** 2;
  const damping = (4 * Math.PI * (1 - bounce)) / duration;
  let { x, v } = state;
  let remaining = Math.min(dt, 1 / 20); // a backgrounded tab must not teleport
  while (remaining > 0) {
    const h = Math.min(MAX_STEP, remaining);
    const a = -stiffness * (x - target) - damping * v;
    v += a * h; // semi-implicit Euler: velocity first, then position
    x += v * h;
    remaining -= h;
  }
  return { x, v };
}

export function isSettled({ x, v }: SpringState, target: number): boolean {
  return Math.abs(x - target) < 0.0005 && Math.abs(v) < 0.005;
}
