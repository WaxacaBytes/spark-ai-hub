/* The studios' 3D viewer: the Hub's own (frontend/src/lib/mesh3d.js), so a
 * model looks the same here as in My files. viewer.js is this file bundled:
 *   cd frontend && NODE_PATH=node_modules npx esbuild ../registry/studio/viewer.src.js \
 *     --bundle --minify --format=esm --external:@sparkjsdev/spark --outfile=../registry/studio/viewer.js
 */
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { EXRLoader } from 'three/examples/jsm/loaders/EXRLoader.js'
import { counts, disposeModel, frame, loadModel, snapshot, studio } from '../../frontend/src/lib/mesh3d.js'

export { snapshot }

/* Show the GLB at `url` in `el`, spinning until it is grabbed. Returns
 * {close, look(how)}. How: 'model' as it is, in the Hub's studio light; 'clay'
 * without its paint; 'normals', which way its surface faces; 'colour', its
 * paint without any light; or the URL of an .exr to light it with. */
export function show(el, url, { onReady, onFail } = {}) {
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true })
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
  el.appendChild(renderer.domElement)
  const { scene, dispose } = studio(renderer)
  const camera = new THREE.PerspectiveCamera(35, 1, 0.01, 100)
  const controls = new OrbitControls(camera, renderer.domElement)
  controls.enableDamping = true
  controls.autoRotate = true
  controls.autoRotateSpeed = 3
  controls.addEventListener('start', () => { controls.autoRotate = false })
  const fit = () => {
    if (!el.clientWidth || !el.clientHeight) return
    renderer.setSize(el.clientWidth, el.clientHeight)
    camera.aspect = el.clientWidth / el.clientHeight
    camera.updateProjectionMatrix()
  }
  const resize = new ResizeObserver(fit)
  resize.observe(el)
  fit()
  let raf = requestAnimationFrame(function draw() {
    controls.update()
    renderer.render(scene, camera)
    raf = requestAnimationFrame(draw)
  })
  let model = null
  let closed = false
  const clay = new THREE.MeshStandardMaterial({ color: 0xb9b9c4, roughness: 0.75, metalness: 0 })
  const normals = new THREE.MeshNormalMaterial()
  const own = new Map()             // each mesh's own material, and that one without light
  const room = scene.environment
  const lights = new Map()          // the surroundings chosen so far, by URL
  let how = 'model'
  const dress = () => {
    for (const [o, { lit, unlit }] of own) o.material = { clay, normals, colour: unlit }[how] ?? lit
    scene.environment = lights.get(how)?.texture ?? room
  }
  loadModel(url, renderer).then(({ model: made, radius }) => {
    if (closed) return disposeModel(made)
    model = made
    model.traverse((o) => {
      if (!o.isMesh) return
      const { map, color, vertexColors, transparent, opacity, alphaTest, depthWrite, side } = o.material
      own.set(o, { lit: o.material, unlit: new THREE.MeshBasicMaterial({
        map, color, vertexColors, transparent, opacity, alphaTest, depthWrite, side, toneMapped: false }) })
    })
    dress()
    scene.add(model)
    controls.minDistance = radius / 2
    controls.maxDistance = frame(camera, radius) * 3
    onReady?.(counts(model))
  }, () => { if (!closed) onFail?.() })
  return {
    async look(next) {
      how = next
      if (next.endsWith('.exr') && !lights.has(next)) {
        const picture = await new EXRLoader().loadAsync(next)
        if (closed) return
        picture.mapping = THREE.EquirectangularReflectionMapping
        const pmrem = new THREE.PMREMGenerator(renderer)
        lights.get(next)?.dispose()         // chosen twice while it loaded
        lights.set(next, pmrem.fromEquirectangular(picture))
        pmrem.dispose()
        picture.dispose()
      }
      dress()
    },
    close() {
      closed = true
      cancelAnimationFrame(raf)
      resize.disconnect()
      controls.dispose()
      for (const [o, { lit, unlit }] of own) {
        o.material = lit
        unlit.dispose()
      }
      disposeModel(model)
      clay.dispose()
      normals.dispose()
      for (const made of lights.values()) made.dispose()
      dispose()
      renderer.dispose()
      renderer.forceContextLoss()
      renderer.domElement.remove()
    },
  }
}
