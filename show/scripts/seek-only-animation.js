// The offline film host seeks the camera and invokes render().
// Three's optional continuous scheduler must never advance a second clock.
export function WebGLAnimation() {
  return {
    setContext() {},
    setAnimationLoop() {},
    stop() {},
    start() { throw new Error('Use the HyperFrames timeline to advance this scene.'); },
  };
}
