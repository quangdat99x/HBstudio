import React, {useMemo} from 'react';
import * as THREE from 'three';
import {useFrame, useThree} from '@react-three/fiber';
import {ThreeCanvas} from '@remotion/three';
import {interpolate, Easing} from 'remotion';
import {EffectComposer} from 'three/examples/jsm/postprocessing/EffectComposer.js';
import {RenderPass} from 'three/examples/jsm/postprocessing/RenderPass.js';
import {UnrealBloomPass} from 'three/examples/jsm/postprocessing/UnrealBloomPass.js';
import {OutputPass} from 'three/examples/jsm/postprocessing/OutputPass.js';
import {clamp} from '../lib/anim';
import {HEIGHT, WIDTH} from '../timeline';
import {DOC_THEME, KitTheme} from '../kit';

// Plan kit (pipeline `recon`, rulebook 4.12, tool "three"): a 3D site plan drawn by three.js inside Remotion.
// For the scenes that answer "who was where, when, which way": a stylised model seen from above, vehicles and
// people as tokens leaving a dotted trail, labels pinned to the objects. Renders with the film (about 0.06 s a
// frame), so it is the cheap partner of the Blender shots, which keep the close, lit, emotional moments.
// Units are metres, y is up, the ground is y = 0. Everything is a function of the current frame: the caller
// computes positions from useCurrentFrame() and passes them in, nothing here keeps state.
// Worked example: engine/showcase/Plan3D.tsx (out/showcase/plan3d_showcase.mp4).

export type V3 = [number, number, number];
export type PlanShot = {pos: V3; target: V3; fov?: number};
const FOV = 32;
type RGB = [number, number, number];
const hdr = (c: RGB) => c as unknown as THREE.Color; // colours brighter than white feed the bloom

export const lerp3 = (a: V3, b: V3, t: number): V3 => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];

// Point at fraction u (0..1) of the length of a polyline on the ground.
export const along = (pts: V3[], u: number): V3 => {
  const seg = pts.slice(1).map((p, i) => Math.hypot(p[0] - pts[i][0], p[2] - pts[i][2]));
  let d = Math.max(0, Math.min(1, u)) * seg.reduce((a, b) => a + b, 0);
  for (let i = 0; i < seg.length; i++) {
    if (d <= seg[i] || i === seg.length - 1) return lerp3(pts[i], pts[i + 1], seg[i] ? Math.min(1, d / seg[i]) : 0);
    d -= seg[i];
  }
  return pts[pts.length - 1];
};

// Camera through keys [frame, position, look-at], eased between each pair.
export const camPath = (keys: [number, V3, V3][], f: number, fov?: number): PlanShot => {
  let i = 0;
  while (i < keys.length - 2 && f > keys[i + 1][0]) i++;
  const [a, b] = [keys[i], keys[Math.min(i + 1, keys.length - 1)]];
  const t = a === b ? 0 : interpolate(f, [a[0], b[0]], [0, 1], {...clamp, easing: Easing.inOut(Easing.cubic)});
  return {pos: lerp3(a[1], b[1], t), target: lerp3(a[2], b[2], t), fov};
};

const Rig: React.FC<{shot: PlanShot; fog: string; density: number}> = ({shot, fog, density}) => {
  const cam = useThree((s) => s.camera) as THREE.PerspectiveCamera;
  const scene = useThree((s) => s.scene);
  cam.position.set(...shot.pos);
  cam.up.set(0, 1, 0);
  cam.lookAt(...shot.target);
  cam.fov = shot.fov ?? FOV;
  cam.near = 0.5;
  cam.far = 500;
  cam.updateProjectionMatrix();
  scene.fog = new THREE.FogExp2(fog, density);
  return null;
};

// Finished frame like a game does it: HDR buffer, lights brighter than white bleed (bloom), then ACES tone mapping
// and sRGB. (engine/PostFx.tsx copies linear values straight to the canvas: right for painted plates, black here.)
const Post: React.FC<{exposure: number; bloom: number}> = ({exposure, bloom}) => {
  const {gl, scene, camera, size} = useThree();
  const [composer, pass] = useMemo(() => {
    const rt = new THREE.WebGLRenderTarget(size.width, size.height, {type: THREE.HalfFloatType, samples: 4});
    const c = new EffectComposer(gl, rt);
    c.addPass(new RenderPass(scene, camera));
    const b = new UnrealBloomPass(new THREE.Vector2(size.width, size.height), 0.42, 0.55, 1.0);
    c.addPass(b);
    c.addPass(new OutputPass());
    return [c, b] as const;
  }, [gl, scene, camera, size.width, size.height]);
  useFrame(() => {
    gl.toneMapping = THREE.ACESFilmicToneMapping;
    gl.toneMappingExposure = exposure;
    pass.strength = bloom;
    composer.render();
  }, 1);
  return null;
};

const SKY = {
  night: {bg: '#0a1226', fog: 0.006, hemi: ['#5b78c8', '#141a22', 1.5] as const, sun: '#9db4ff', sunI: 2.6, sunPos: [-30, 46, 24] as V3, ground: '#1a2a22', exposure: 1.25},
  day: {bg: '#b9c6d6', fog: 0.0035, hemi: ['#cfe0ff', '#5a5446', 1.9] as const, sun: '#ffe2bd', sunI: 4.2, sunPos: [34, 40, 26] as V3, ground: '#4c6a3a', exposure: 0.95},
};

// The canvas, camera, sky, moon/sun with shadows, ground and the finishing pass. Children are the model.
// span = half-width (m) of the area that must receive sun shadows, centred on the origin.
export const PlanStage: React.FC<{
  shot: PlanShot; time?: 'night' | 'day'; exposure?: number; bloom?: number; ground?: string; span?: number; children: React.ReactNode;
}> = ({shot, time = 'night', exposure, bloom = 0.42, ground, span = 46, children}) => {
  const s = SKY[time];
  return (
    <ThreeCanvas width={WIDTH} height={HEIGHT} shadows gl={{antialias: true, alpha: false}}
      camera={{fov: shot.fov ?? FOV, near: 0.5, far: 500, position: shot.pos}} style={{background: '#000'}}>
      <Rig shot={shot} fog={s.bg} density={s.fog} />
      <color attach="background" args={[s.bg]} />
      <hemisphereLight args={[s.hemi[0], s.hemi[1], s.hemi[2]]} />
      <directionalLight position={s.sunPos} color={s.sun} intensity={s.sunI} castShadow shadow-mapSize={[4096, 4096]} shadow-bias={-0.0006}
        shadow-camera-left={-span} shadow-camera-right={span} shadow-camera-top={span} shadow-camera-bottom={-span} shadow-camera-far={200} />
      <mesh rotation={[-Math.PI / 2, 0, 0]} receiveShadow>
        <planeGeometry args={[600, 600]} />
        <meshStandardMaterial color={ground ?? s.ground} roughness={1} />
      </mesh>
      {children}
      <Post exposure={exposure ?? s.exposure} bloom={bloom} />
    </ThreeCanvas>
  );
};

// ---------- model pieces ----------
// p = centre, s = size (x, y, z). glow: emissive colour for lit signs, screens.
export const Block: React.FC<{p: V3; s: V3; c: string; rough?: number; cast?: boolean; ry?: number}> = ({p, s, c, rough = 0.85, cast = true, ry = 0}) => (
  <mesh position={p} rotation={[0, ry, 0]} castShadow={cast} receiveShadow>
    <boxGeometry args={s} />
    <meshStandardMaterial color={c} roughness={rough} />
  </mesh>
);

// A flat patch on the ground (path, lawn, driveway, room floor): x/z centre and size.
export const Patch: React.FC<{x: number; z: number; w: number; d: number; c: string; h?: number}> = ({x, z, w, d, c, h = 0.05}) => (
  <Block p={[x, h / 2, z]} s={[w, h, d]} c={c} cast={false} />
);

// A road along X between z0 and z1 with kerbs and a dashed centre line.
export const Road: React.FC<{x0: number; x1: number; z0: number; z1: number; kerb?: number}> = ({x0, x1, z0, z1, kerb = 1.8}) => {
  const [cx, len, cz] = [(x0 + x1) / 2, x1 - x0, (z0 + z1) / 2];
  return (
    <>
      <Block p={[cx, -0.02, cz]} s={[len, 0.06, z1 - z0]} c="#1a1d26" rough={0.5} cast={false} />
      <Block p={[cx, 0.03, z0 - kerb / 2]} s={[len, 0.1, kerb]} c="#3b3a37" cast={false} />
      <Block p={[cx, 0.03, z1 + kerb / 2]} s={[len, 0.1, kerb]} c="#3b3a37" cast={false} />
      {Array.from({length: Math.floor(len / 5)}, (_, k) => <Block key={k} p={[x0 + 2.5 + k * 5, 0.012, cz]} s={[2.2, 0.01, 0.12]} c="#6b6a60" cast={false} />)}
    </>
  );
};

// A building as a block with a hipped roof. front: +1 = the facade looks toward +z, -1 toward -z.
// lit 0..1 = windows glow and spill warm light; door = x offset of the front door (hero buildings).
export const House: React.FC<{
  x: number; z: number; w?: number; d?: number; h?: number; front?: 1 | -1; wall?: string; roof?: string; lit?: number; door?: number; flat?: boolean;
}> = ({x, z, w = 8.8, d = 6.4, h = 2.75, front = 1, wall = '#3a2a25', roof = '#231d22', lit = 0, door, flat}) => {
  const fz = front * (d / 2 + 0.01);
  return (
    <group position={[x, 0, z]}>
      <Block p={[0, h / 2, 0]} s={[w, h, d]} c={wall} />
      {flat ? <Block p={[0, h + 0.08, 0]} s={[w + 0.5, 0.16, d + 0.5]} c={roof} /> : (
        <mesh position={[0, h + 0.95, 0]} rotation={[0, Math.PI / 4, 0]} scale={[(w + 1) / 6.9, 1, (d + 1) / 6.9]} castShadow>
          <coneGeometry args={[4.9, 1.9, 4, 1]} />
          <meshStandardMaterial color={roof} roughness={0.7} flatShading />
        </mesh>
      )}
      {[-w * 0.29, w * 0.31].map((wx) => (
        <mesh key={wx} position={[wx, h * 0.56, fz]} rotation={[0, front < 0 ? Math.PI : 0, 0]}>
          <planeGeometry args={[w * 0.19, h * 0.44]} />
          <meshBasicMaterial color={lit > 0 ? '#ffb054' : '#0c1320'} toneMapped={false} />
        </mesh>
      ))}
      {lit > 0 && <pointLight position={[0, h * 0.6, fz + front * 1.5]} color="#ffb054" intensity={7 * lit} distance={12} decay={2} />}
      {door !== undefined && (
        <>
          <mesh position={[door, 1.06, fz + front * 0.005]} rotation={[0, front < 0 ? Math.PI : 0, 0]}>
            <planeGeometry args={[1.0, 2.12]} />
            <meshBasicMaterial color="#2a1408" />
          </mesh>
          <Block p={[door, h - 0.22, fz + front * 0.63]} s={[2.3, 0.1, 1.25]} c="#b9b0a0" />
          <Block p={[door, 0.07, fz + front * 0.63]} s={[2.2, 0.14, 1.3]} c="#5a5750" cast={false} />
          {lit > 0 && <pointLight position={[door, h - 0.55, fz + front * 0.7]} color="#ffb060" intensity={6.5 * lit} distance={10} decay={2} castShadow shadow-mapSize={[1024, 1024]} shadow-bias={-0.004} />}
        </>
      )}
    </group>
  );
};

export const Tree: React.FC<{x: number; z: number; s?: number; leaf?: string}> = ({x, z, s = 1, leaf = '#1b3320'}) => (
  <group position={[x, 0, z]} scale={s}>
    <mesh position={[0, 1.1, 0]} castShadow>
      <cylinderGeometry args={[0.1, 0.18, 2.2, 6]} />
      <meshStandardMaterial color="#2a1c14" roughness={0.9} />
    </mesh>
    {[[0, 3.1, 0, 1.25], [0.75, 2.7, 0.3, 0.9], [-0.7, 2.75, -0.2, 0.95], [0.1, 3.75, -0.3, 0.8]].map(([a, b, c, r], i) => (
      <mesh key={i} position={[a, b, c]} castShadow>
        <icosahedronGeometry args={[r, 1]} />
        <meshStandardMaterial color={leaf} roughness={0.9} flatShading />
      </mesh>
    ))}
  </group>
);

// A spot light with an aim point (three needs the target object in the scene).
export const Aimed: React.FC<{from: V3; to: V3; color: string; intensity: number; angle: number; distance: number; shadow?: boolean}> = ({from, to, color, intensity, angle, distance, shadow}) => {
  const target = useMemo(() => new THREE.Object3D(), []);
  target.position.set(...to);
  return (
    <>
      <primitive object={target} />
      <spotLight position={from} target={target} color={color} intensity={intensity} angle={angle} penumbra={0.8} distance={distance} decay={2}
        castShadow={shadow} shadow-mapSize={[1024, 1024]} shadow-bias={-0.003} />
    </>
  );
};

// Street lamp: the arm reaches toward `side` (+1 = +z). on = false by day. Give `shadow` to the two nearest the action only.
export const Lamp: React.FC<{x: number; z: number; side?: 1 | -1; on?: boolean; shadow?: boolean}> = ({x, z, side = 1, on = true, shadow}) => (
  <group position={[x, 0, z]}>
    <mesh position={[0, 2.3, 0]}>
      <cylinderGeometry args={[0.05, 0.06, 4.6, 6]} />
      <meshStandardMaterial color="#15171c" roughness={0.5} metalness={0.6} />
    </mesh>
    <Block p={[0, 4.6, side * 0.5]} s={[0.07, 0.07, 1.0]} c="#15171c" cast={false} />
    {on && (
      <>
        <mesh position={[0, 4.52, side * 1.0]}>
          <sphereGeometry args={[0.14, 12, 8]} />
          <meshBasicMaterial color={hdr([2.3, 1.25, 0.42])} toneMapped={false} />
        </mesh>
        <Aimed from={[0, 4.45, side * 1.0]} to={[0, 0, side * 1.7]} color="#ff9a3c" intensity={330} angle={1.05} distance={24} shadow={shadow} />
      </>
    )}
  </group>
);

// A vehicle token: p = position on the ground, heading in radians (0 = nose toward +x), lights 0..1,
// roll = distance driven so far (m) for the wheels. size = [length, width, height].
export const Car: React.FC<{p: V3; heading?: number; lights?: number; roll?: number; body?: string; size?: V3}> = ({p, heading = 0, lights = 1, roll = 0, body = '#232834', size = [4.7, 1.9, 1.7]}) => {
  const [L, W, H] = size;
  const target = useMemo(() => [new THREE.Object3D(), new THREE.Object3D()], []);
  return (
    <group position={p} rotation={[0, -heading, 0]}>
      <Block p={[0, H * 0.42, 0]} s={[L, H * 0.44, W]} c={body} rough={0.28} />
      <Block p={[-L * 0.1, H * 0.81, 0]} s={[L * 0.62, H * 0.36, W * 0.9]} c="#151a24" rough={0.12} />
      {[-L * 0.3, L * 0.3].map((wx) => [-W * 0.48, W * 0.48].map((wz) => (
        <mesh key={`${wx}${wz}`} position={[wx, 0.36, wz]} rotation={[Math.PI / 2, -roll / 0.36, 0]} castShadow>
          <cylinderGeometry args={[0.36, 0.36, 0.26, 14]} />
          <meshStandardMaterial color="#050506" roughness={0.8} />
        </mesh>
      )))}
      {[-W * 0.3, W * 0.3].map((wz, k) => {
        target[k].position.set(L / 2 + 10, 0, wz * 1.6);
        return (
          <React.Fragment key={wz}>
            <mesh position={[L / 2 + 0.01, H * 0.42, wz]} rotation={[0, Math.PI / 2, 0]}>
              <planeGeometry args={[0.32, 0.13]} />
              <meshBasicMaterial color={hdr([3.4 * lights + 0.05, 3.0 * lights + 0.05, 2.3 * lights + 0.05])} toneMapped={false} />
            </mesh>
            <mesh position={[-L / 2 - 0.01, H * 0.5, wz]} rotation={[0, -Math.PI / 2, 0]}>
              <planeGeometry args={[0.3, 0.12]} />
              <meshBasicMaterial color={hdr([1.6 * lights + 0.12, 0.03, 0.02])} toneMapped={false} />
            </mesh>
            <primitive object={target[k]} />
            {lights > 0.01 && <spotLight position={[L / 2 + 0.05, H * 0.44, wz]} target={target[k]} color="#ffe2b0" intensity={520 * lights} angle={0.5} penumbra={0.7} distance={34} decay={2} />}
          </React.Fragment>
        );
      })}
    </group>
  );
};

// A person as a faceless token with a coloured ring on the ground. step = any number that grows while walking
// (frames work) for the bob; 0 or undefined = standing. show 0..1 scales the token in.
export const Person: React.FC<{p: V3; step?: number; ring?: RGB; body?: string; h?: number; show?: number; lean?: V3}> = ({p, step, ring = [2.6, 0.5, 0.35], body = '#1c212c', h = 1, show = 1, lean = [0, 0, 0]}) => {
  if (show <= 0) return null;
  const bob = step ? Math.abs(Math.sin(step / 3.4)) * 0.05 : 0;
  return (
    <group position={[p[0], p[1] + bob, p[2]]} scale={show}>
      <group scale={h}>
        <mesh position={[lean[0] * 0.06, 0.82, lean[2] * 0.06]} castShadow>
          <capsuleGeometry args={[0.2, 0.86, 6, 14]} />
          <meshStandardMaterial color={body} roughness={0.55} />
        </mesh>
        <mesh position={[lean[0] * 0.1, 1.6, lean[2] * 0.1]} castShadow>
          <sphereGeometry args={[0.15, 14, 10]} />
          <meshStandardMaterial color={body} roughness={0.55} />
        </mesh>
      </group>
      <mesh position={[0, 0.04, 0]} rotation={[-Math.PI / 2, 0, 0]}>
        <ringGeometry args={[0.3, 0.37, 28]} />
        <meshBasicMaterial color={hdr(ring)} toneMapped={false} transparent opacity={0.9} depthWrite={false} />
      </mesh>
    </group>
  );
};

// The way already travelled: glowing dots on the ground along pts, drawn up to fraction u.
export const Trail: React.FC<{pts: V3[]; u: number; color?: string; w?: number; fade?: number; dots?: number}> = ({pts, u, color = '#ff5a45', w = 0.08, fade = 1, dots = 44}) => (
  <>
    {Array.from({length: dots + 1}, (_, k) => k / dots).filter((q) => q <= u).map((q) => {
      const p = along(pts, q);
      return (
        <mesh key={q} position={[p[0], 0.06, p[2]]} rotation={[-Math.PI / 2, 0, 0]}>
          <circleGeometry args={[w, 10]} />
          <meshBasicMaterial color={color} transparent opacity={0.85 * fade} toneMapped={false} depthWrite={false} />
        </mesh>
      );
    })}
  </>
);

// One expanding ring (a knock, a shot heard, a phone ringing): t 0..1 over its life; facing 'wall' (+z) or 'ground'.
export const Pulse: React.FC<{p: V3; t: number; color?: RGB; size?: number; facing?: 'wall' | 'ground'}> = ({p, t, color = [2.4, 1.5, 0.7], size = 1.5, facing = 'wall'}) => {
  if (t < 0 || t > 1) return null;
  return (
    <mesh position={p} rotation={facing === 'ground' ? [-Math.PI / 2, 0, 0] : [0, 0, 0]} scale={0.2 + t * size}>
      <ringGeometry args={[0.46, 0.5, 40]} />
      <meshBasicMaterial color={hdr(color)} toneMapped={false} transparent opacity={1 - t} depthWrite={false} side={THREE.DoubleSide} />
    </mesh>
  );
};

// ---------- labels pinned to the model (DOM, drawn over the canvas) ----------
// projector(shot) gives the screen position (px) of a 3D point for the same camera the stage uses this frame.
export const projector = (shot: PlanShot) => {
  const cam = new THREE.PerspectiveCamera(shot.fov ?? FOV, WIDTH / HEIGHT, 0.5, 500);
  cam.position.set(...shot.pos);
  cam.lookAt(...shot.target);
  cam.updateMatrixWorld();
  cam.updateProjectionMatrix();
  return (p: V3) => {
    const v = new THREE.Vector3(...p).project(cam);
    return {x: (v.x * 0.5 + 0.5) * WIDTH, y: (-v.y * 0.5 + 0.5) * HEIGHT};
  };
};

export const Pin: React.FC<{at: {x: number; y: number}; text: string; sub?: string; o?: number; color?: string; rise?: number; theme?: KitTheme}> = ({at, text, sub, o = 1, color, rise = 92, theme = DOC_THEME}) => {
  const c = color ?? theme.accent;
  return (
    <div style={{position: 'absolute', left: at.x, top: at.y, opacity: o, fontFamily: theme.mono}}>
      <div style={{position: 'absolute', left: 0, top: -rise, width: 1.5, height: rise, background: c, opacity: 0.8}} />
      <div style={{position: 'absolute', left: 10, top: -rise - 8, whiteSpace: 'nowrap'}}>
        <div style={{fontSize: 22, letterSpacing: '0.14em', color: theme.color, textShadow: '0 2px 10px #000'}}>{text}</div>
        {sub && <div style={{fontSize: 15, letterSpacing: '0.16em', color: theme.dim, marginTop: 3, textShadow: '0 2px 10px #000'}}>{sub}</div>}
      </div>
      <div style={{position: 'absolute', left: -4, top: -4, width: 9, height: 9, borderRadius: 5, background: c}} />
    </div>
  );
};
