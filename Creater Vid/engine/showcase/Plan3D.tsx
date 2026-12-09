import React from 'react';
import {AbsoluteFill, Easing, interpolate, useCurrentFrame} from 'remotion';
import {Grain, Letterbox, LETTERBOX, Vignette} from '../src/components/Overlays';
import {clamp} from '../src/lib/anim';
import {NEWS_THEME} from '../src/kit';
import {along, Block, camPath, Car, House, Lamp, Patch, Person, Pin, PlanStage, projector, Pulse, Road, Trail, Tree, V3} from '../src/plan3d';

// Worked example of the plan kit on an invented street: a car arrives and stops, four people walk to a door, a knock.
// Re-render inside engine/: npx remotion render showcase/index.ts Plan3DShowcase out/showcase/plan3d_showcase.mp4 --gl=angle
// The pattern for a film scene: 1) the timeline of the scene as constants, 2) positions as functions of the frame,
// 3) the model (built once, same for every frame), 4) the moving pieces, 5) labels projected with the same camera.
export const PLAN3D_LEN = 390;
const T = {...NEWS_THEME, accent: '#ffad42', color: '#f4efe6', dim: '#cfc6b8'};

// 1) timeline (frames)
const CAR = {from: 0, to: 135, x0: -24, x1: -1.4, z: 10.6, lightsOff: 156};
const WALK = {from: 172, len: 150, gap: 9};
const KNOCKS = [338, 352, 366];
const ROUTES: V3[][] = [
  [[-0.6, 0, 9.4], [0.6, 0, 8.3], [0.6, 0, 7.0], [0.6, 0, 2.3]],
  [[-2.2, 0, 9.4], [0.3, 0, 8.6], [0.45, 0, 7.0], [0.1, 0, 3.25]],
  [[-0.6, 0, 11.8], [1.4, 0, 9.0], [0.8, 0, 7.0], [1.1, 0, 3.4]],
  [[-2.2, 0, 11.8], [-3.4, 0, 9.2], [0.5, 0, 8.4], [0.55, 0, 4.2]],
];

// 2) positions from the frame
const carX = (f: number) => CAR.x0 + (CAR.x1 - CAR.x0) * (1 - Math.pow(1 - interpolate(f, [CAR.from, CAR.to], [0, 1], clamp), 2.2));
const walkU = (f: number, i: number) => interpolate(f, [WALK.from + i * WALK.gap, WALK.from + i * WALK.gap + WALK.len], [0, 1], {...clamp, easing: Easing.inOut(Easing.sin)});

// 3) the model: one street, built once
const Street: React.FC = () => (
  <>
    <Road x0={-80} x1={80} z0={8.9} z1={16.4} />
    <Patch x={0.6} z={5.0} w={1.2} d={4.4} c="#56534c" h={0.08} />
    <Patch x={6.75} z={4.4} w={2.9} d={7.2} c="#4a4842" h={0.07} />
    <Patch x={-3.4} z={4.9} w={6.4} d={4.2} c="#16301b" />
    <Patch x={3.2} z={4.9} w={3.9} d={4.2} c="#16301b" />
    <Block p={[-3.43, 0.3, 7.05]} s={[6.35, 0.6, 0.2]} c="#6b4a35" />
    <Block p={[3.28, 0.3, 7.05]} s={[3.65, 0.6, 0.2]} c="#6b4a35" />
    <House x={0} z={0} wall="#7a3524" roof="#5a231b" lit={1} door={0.6} />
    {[-30, -15, 17, 32].map((x, k) => <House key={x} x={x} z={-0.4 * (k % 2)} wall={['#3a2a25', '#42352c'][k % 2]} roof={['#231d22', '#1c2530'][k % 2]} />)}
    {[-36, -22, -8, 7, 21, 36].map((x, k) => <House key={x} x={x} z={25} front={-1} wall={['#42352c', '#3a2a25'][k % 2]} roof={['#1c2530', '#231d22'][k % 2]} lit={k === 4 ? 0.7 : 0} />)}
    {[[-6.2, 4.5, 0.85], [9.6, 2, 1], [-9, -6, 1.2], [4, -8.5, 1.3], [-20, 4.5, 1], [24, 5, 1.1], [-13, 19.6, 1.1], [1, 19.6, 0.9], [14, 19.6, 1.1], [28, 20, 1], [-28, 20, 1], [-22, -9, 1.3], [22, -9, 1.2]]
      .map(([x, z, s], k) => <Tree key={k} x={x} z={z} s={s} />)}
    {[-18, -4.6, 13, 30].map((x, k) => <Lamp key={x} x={x} z={8.4} side={1} shadow={k === 1 || k === 2} />)}
    {[-11, 20].map((x) => <Lamp key={x} x={x} z={17} side={-1} />)}
  </>
);

export const Plan3DShowcase: React.FC = () => {
  const f = useCurrentFrame();
  const shot = camPath([[0, [-9, 50, 21], [-9, 0, 8.5]], [150, [-3, 30, 30], [-2.5, 0, 7.5]], [PLAN3D_LEN, [9.5, 12.5, 23.5], [0.4, 0.9, 3.2]]], f);
  const proj = projector(shot);
  const x = carX(f);
  const people = ROUTES.map((r, i) => along(r, walkU(f, i)));
  const fadeIn = interpolate(f, [0, 14], [0, 1], clamp);
  const o = (a: number, b: number, c: number, d: number) => Math.min(interpolate(f, [a, b], [0, 1], clamp), interpolate(f, [c, d], [1, 0], clamp));
  return (
    <AbsoluteFill style={{backgroundColor: '#000'}}>
      <AbsoluteFill style={{opacity: fadeIn}}>
        <PlanStage shot={shot} time="night">
          <Street />
          {/* 4) the moving pieces */}
          <Trail pts={[[CAR.x0, 0, CAR.z], [CAR.x1 - 2.2, 0, CAR.z]]} u={interpolate(f, [CAR.from, CAR.to], [0, 1], clamp)} color="#ffc061" w={0.11} fade={interpolate(f, [200, 260], [1, 0.35], clamp)} />
          <Car p={[x, 0, CAR.z]} roll={x - CAR.x0} lights={interpolate(f, [CAR.lightsOff, CAR.lightsOff + 6], [1, 0], clamp)} />
          {ROUTES.map((r, i) => <Trail key={i} pts={r} u={walkU(f, i)} w={0.07} />)}
          {people.map((p, i) => {
            const u = walkU(f, i);
            return <Person key={i} p={p} step={u > 0 && u < 1 ? f + i * 7 : 0} show={interpolate(f, [WALK.from + i * WALK.gap - 10, WALK.from + i * WALK.gap], [0, 1], clamp)}
              lean={i === 0 ? [0, 0, -interpolate(f, [KNOCKS[0] - 14, KNOCKS[0]], [0, 1], clamp)] : undefined} />;
          })}
          {KNOCKS.map((k) => <Pulse key={k} p={[0.6, 1.2, 3.24]} t={(f - k) / 16} />)}
        </PlanStage>
      </AbsoluteFill>
      {/* 5) labels: same camera, DOM on top */}
      <Pin at={proj([x, 1.7, CAR.z])} text="VEHICLE" sub={f < CAR.to ? 'ARRIVING' : 'STOPPED'} o={o(16, 30, 176, 190)} theme={T} />
      <Pin at={proj([people[0][0], 1.8, people[0][2]])} text="4 PEOPLE" sub="WALKING TO THE DOOR" o={o(WALK.from + 6, WALK.from + 20, 320, 334)} color="#ff5a45" theme={T} />
      <Pin at={proj([0.6, 2.6, 3.3])} text="FRONT DOOR" sub={f >= KNOCKS[0] ? 'KNOCKING' : undefined} o={interpolate(f, [300, 316], [0, 1], clamp)} rise={120} theme={T} />
      <div style={{position: 'absolute', top: LETTERBOX + 30, left: 44, fontFamily: T.mono, opacity: fadeIn}}>
        <div style={{fontSize: 26, letterSpacing: '0.2em', color: T.color, textShadow: T.shadow}}>SITE PLAN</div>
        <div style={{fontSize: 17, letterSpacing: '0.22em', color: T.dim, marginTop: 6, textShadow: T.shadow}}>PLAN KIT SHOWCASE · INVENTED STREET</div>
      </div>
      <div style={{position: 'absolute', top: LETTERBOX + 30, right: 56, textAlign: 'right', fontFamily: T.mono, opacity: fadeIn}}>
        <div style={{fontSize: 40, letterSpacing: '0.08em', color: T.color, textShadow: T.shadow}}>T + 00:{String(Math.floor(f / 30)).padStart(2, '0')}</div>
        <div style={{fontSize: 15, letterSpacing: '0.22em', color: T.dim, marginTop: 4, textShadow: T.shadow}}>SCENE TIME</div>
      </div>
      <div style={{position: 'absolute', bottom: LETTERBOX + 16, left: 40, fontFamily: T.mono, fontSize: 15, letterSpacing: '0.2em', color: 'rgba(244,239,230,0.55)'}}>
        ILLUSTRATION · POSITIONS AND ROUTES ARE INVENTED
      </div>
      <Vignette />
      <Grain />
      <Letterbox />
    </AbsoluteFill>
  );
};
