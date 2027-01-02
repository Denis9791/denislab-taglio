"""Anteprime realistiche dei portachiavi (Denis Lab).
Legge i lavori dal database, crea il modello con il motore del sito, lo fotografa con Blender
e mette le immagini nelle foto dell'ordine. I registri sono pubblici: niente nomi né email."""
import base64, io, json, math, os, struct, sys, tempfile, urllib.request, uuid

SITE = os.environ.get("SITE", "https://www.denislab.ch")
URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
KEY = os.environ.get("SUPABASE_SERVICE_KEY", "")
W, H = 1400, 1050
SAMPLES = int(os.environ.get("SAMPLES", "40"))
NOTE_VECCHIE = ["Anteprima 3D del tuo pezzo", "Visto da sopra", "Visto di lato", "Visto da vicino"]
N_CHIAVI = "Con le chiavi (anteprima simulata)"
N_STRATI = "Strati da vicino (anteprima simulata)"
N_TUTTI = "Tutto l'ordine (solo per te)"


# ---------- database ----------
def api(path, data=None, method=None, headers=None, raw=False):
    h = {"apikey": KEY, "Authorization": "Bearer " + KEY}
    if data is not None and not raw:
        data = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    req = urllib.request.Request(URL + path, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=90) as r:
        body = r.read()
    return json.loads(body) if body else None


# ---------- modello (lo stesso del sito) ----------
def modelli(designs):
    from playwright.sync_api import sync_playwright
    out = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.goto(SITE + "/robots.txt", wait_until="domcontentloaded")
        for d in designs:
            res = pg.evaluate("""async (p) => {
              globalThis.__DL_WASM_URL = '/manifold.wasm';
              const A = await import('/assets/dl-v16-k3d-Q2INFOH2-v2.js');
              const m = await A.makeModel('keychain', {text: String(p.text||'').slice(0,14), font: p.font||'slab', size: p.size||'M',
                hole: p.hole||'left', mode: p.mode === 'single' ? 'single' : 'contour',
                colors: p.paint ? {solid:'#F6F6F4'} : p.colors||{}, nfc: !!p.nfc_link}, ['parts']);
              return m.partsStl.map(u => { const s = u.stl.buffer ? u.stl : new Uint8Array(u.stl); let t = '';
                for (const c of s) t += String.fromCharCode(c); return [u.hex, btoa(t)]; });
            }""", d)
            parti = []
            for hexc, b64 in res:
                s = base64.b64decode(b64)
                n = struct.unpack("<I", s[80:84])[0]
                tri = [tuple(struct.unpack("<3f", s[84 + i * 50 + 12 + k * 12:84 + i * 50 + 24 + k * 12]) for k in range(3)) for i in range(n)]
                parti.append((hexc.lstrip("#"), tri))
            out.append(prepara(parti))
        b.close()
    return out


def prepara(parti):
    """Centra il pezzo, lo appoggia sul piano e trova il foro per l'anello."""
    tutti = [v for _, t in parti for tri in t for v in tri]
    mn = [min(v[i] for v in tutti) for i in range(3)]
    mx = [max(v[i] for v in tutti) for i in range(3)]
    c = ((mn[0] + mx[0]) / 2, (mn[1] + mx[1]) / 2, mn[2])
    parti = [(h, [tuple((v[0] - c[0], v[1] - c[1], v[2] - c[2]) for v in tri) for tri in t]) for h, t in parti]
    # bordi della faccia di sotto: quelli usati una volta sola formano contorno e fori
    chiave = lambda v: (round(v[0], 2), round(v[1], 2))
    conta = {}
    for _, t in parti:
        for tri in t:
            if max(v[2] for v in tri) < 0.01:
                for i in range(3):
                    e = tuple(sorted((chiave(tri[i]), chiave(tri[(i + 1) % 3]))))
                    conta[e] = conta.get(e, 0) + 1
    vicini = {}
    for (a, b), n in conta.items():
        if n == 1:
            vicini.setdefault(a, set()).add(b)
            vicini.setdefault(b, set()).add(a)
    visti, foro, meglio = set(), None, 0.12
    for s in vicini:
        if s in visti:
            continue
        giro, coda = [], [s]
        visti.add(s)
        while coda:
            q = coda.pop()
            giro.append(q)
            for r in vicini[q]:
                if r not in visti:
                    visti.add(r)
                    coda.append(r)
        if len(giro) < 12:
            continue
        cx, cy = sum(q[0] for q in giro) / len(giro), sum(q[1] for q in giro) / len(giro)
        rr = [math.hypot(q[0] - cx, q[1] - cy) for q in giro]
        m = sum(rr) / len(rr)
        scarto = (max(rr) - min(rr)) / m if m else 9
        if 1.5 < m < 4.5 and scarto < meglio:
            foro, meglio = (cx, cy), scarto
    return {"parti": parti, "dim": (mx[0] - mn[0], mx[1] - mn[1], mx[2] - mn[2]), "foro": foro}


# ---------- scena Blender ----------
def scena(tipo, pezzi, uscita):
    import bpy, bmesh
    from mathutils import Vector, Matrix
    bpy.ops.wm.read_factory_settings(use_empty=True)
    S = bpy.context.scene

    def lin(h):
        f = lambda c: c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4
        return tuple(f(int(h[i:i + 2], 16) / 255) for i in (0, 2, 4)) + (1,)

    def mat(nome, col, rough=.45, metal=0, strati=False):
        m = bpy.data.materials.new(nome)
        m.use_nodes = True
        nt = m.node_tree
        N, L = nt.nodes, nt.links
        b = N["Principled BSDF"]
        b.inputs["Base Color"].default_value = lin(col)
        b.inputs["Roughness"].default_value = rough
        b.inputs["Metallic"].default_value = metal
        if not strati:
            return m
        g, tc, sp = N.new("ShaderNodeNewGeometry"), N.new("ShaderNodeTexCoord"), N.new("ShaderNodeSeparateXYZ")
        L.new(tc.outputs["Object"], sp.inputs[0])

        def op(o, a, bb=None):
            n = N.new("ShaderNodeMath")
            n.operation = o
            for i, v in enumerate((a, bb)):
                if v is None:
                    continue
                if isinstance(v, (int, float)):
                    n.inputs[i].default_value = v
                else:
                    L.new(v, n.inputs[i])
            return n.outputs[0]
        # strati da 0,2 mm sui fianchi, linee di stampa sopra
        lato = op("ABSOLUTE", op("SINE", op("MULTIPLY", sp.outputs["Z"], math.pi / .2)))
        diag = op("ABSOLUTE", op("SINE", op("MULTIPLY", op("ADD", sp.outputs["X"], sp.outputs["Y"]), math.pi / .6)))
        nz = N.new("ShaderNodeSeparateXYZ")
        L.new(g.outputs["True Normal"], nz.inputs[0])
        sopra = op("GREATER_THAN", op("ABSOLUTE", nz.outputs["Z"]), .7)
        alt = op("ADD", op("MULTIPLY", op("POWER", lato, .5), op("SUBTRACT", 1, sopra)),
                 op("MULTIPLY", op("MULTIPLY", op("POWER", diag, .5), sopra), .4))
        bu = N.new("ShaderNodeBump")
        bu.inputs["Strength"].default_value = 1.0
        bu.inputs["Distance"].default_value = .16
        L.new(alt, bu.inputs["Height"])
        L.new(bu.outputs[0], b.inputs["Normal"])
        solco = op("MULTIPLY", op("SUBTRACT", 1, op("POWER", lato, .6)), op("SUBTRACT", 1, sopra))
        mix = N.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        L.new(op("MULTIPLY", solco, .75), mix.inputs["Factor"])
        cc = lin(col)
        mix.inputs["A"].default_value = cc
        mix.inputs["B"].default_value = (cc[0] * .45, cc[1] * .45, cc[2] * .45, 1)
        L.new(mix.outputs["Result"], b.inputs["Base Color"])
        return m

    def obj(nome, verts, faces, m):
        me = bpy.data.meshes.new(nome)
        me.from_pydata(verts, [], faces)
        me.update()
        o = bpy.data.objects.new(nome, me)
        S.collection.objects.link(o)
        me.materials.append(m)
        return o

    def vuoto(padre=None):
        o = bpy.data.objects.new("v", None)
        S.collection.objects.link(o)
        o.parent = padre
        return o

    acciaio = mat("acciaio", "C9CBD0", .22, 1)

    def tubo(punti, r, m, padre):
        cu = bpy.data.curves.new("c", "CURVE")
        cu.dimensions = "3D"
        cu.bevel_depth = r
        cu.bevel_resolution = 8
        cu.use_fill_caps = True
        sp = cu.splines.new("POLY")
        sp.points.add(len(punti) - 1)
        for i, p in enumerate(punti):
            sp.points[i].co = (*p, 1)
        sp.use_smooth = True
        o = bpy.data.objects.new("anello", cu)
        S.collection.objects.link(o)
        cu.materials.append(m)
        o.parent = padre

    def piastra(contorno, buco, m, padre, sp=2.0):
        bm = bmesh.new()
        es = []
        for giro in (contorno, buco):
            vs = [bm.verts.new((x, y, -sp / 2)) for x, y in giro]
            es += [bm.edges.new((vs[i], vs[(i + 1) % len(vs)])) for i in range(len(vs))]
        f = bmesh.ops.triangle_fill(bm, use_beauty=True, use_dissolve=False, edges=es)["geom"]
        ex = bmesh.ops.extrude_face_region(bm, geom=[g for g in f if isinstance(g, bmesh.types.BMFace)])["geom"]
        bmesh.ops.translate(bm, verts=[g for g in ex if isinstance(g, bmesh.types.BMVert)], vec=(0, 0, sp))
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        me = bpy.data.meshes.new("k")
        bm.to_mesh(me)
        bm.free()
        o = bpy.data.objects.new("chiave", me)
        S.collection.objects.link(o)
        me.materials.append(m)
        md = o.modifiers.new("b", "BEVEL")
        md.width, md.segments, md.limit_method = .35, 3, "ANGLE"
        o.parent = padre
        return o

    def portachiavi(pz, dove, giro, chiavi):
        """Restituisce il punto del foro (nel mondo) e la direzione verso cui esce l'anello."""
        radice = vuoto()
        radice.location = dove
        radice.rotation_euler = (0, 0, math.radians(giro))
        tag = vuoto(radice)
        for hexc, tri in pz["parti"]:
            V = [v for t in tri for v in t]
            o = obj("p", V, [(3 * i, 3 * i + 1, 3 * i + 2) for i in range(len(tri))], mat("f", hexc, .42, strati=True))
            bm = bmesh.new()
            bm.from_mesh(o.data)
            bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=.002)
            bm.to_mesh(o.data)
            bm.free()
            o.parent = tag
        M = Matrix.Translation(dove) @ Matrix.Rotation(math.radians(giro), 4, "Z")
        if not pz["foro"]:
            return M @ Vector((0, 0, 1.5)), Vector((-1, 0, 0))
        fx, fy = pz["foro"]
        lx, ly, sp = pz["dim"]
        # l'anello esce dal lato più vicino al foro
        lati = {(-1, 0): fx + lx / 2, (1, 0): lx / 2 - fx, (0, 1): ly / 2 - fy}
        d = Vector((*min(lati, key=lati.get), 0))
        lungo = lx if d.x else ly
        # il pezzo si appoggia sull'anello: si alza dalla parte del foro
        perno = -d * (lungo / 2)
        dist = (Vector((fx, fy, 0)) - perno).dot(d)
        al = math.asin(min(.45, max(0, 7.0 / max(dist, 1))))
        T = Matrix.Translation(perno) @ Matrix.Rotation(al, 4, Vector((0, 0, 1)).cross(d) * -1) @ Matrix.Translation(-perno)
        if (T @ Vector((fx, fy, sp / 2))).z < sp / 2:
            T = Matrix.Translation(perno) @ Matrix.Rotation(-al, 4, Vector((0, 0, 1)).cross(d) * -1) @ Matrix.Translation(-perno)
        tag.matrix_local = T
        P0 = T @ Vector((fx, fy, sp / 2))
        g = vuoto(radice)
        g.matrix_local = Matrix.Translation(P0) @ Matrix.Rotation(math.atan2(d.y, d.x) - math.pi, 4, "Z")
        # da qui in poi: foro nell'origine, anello verso -X
        R, e = 9.5, math.radians(55)
        C, N = Vector((-R, 0, 0)), Vector((0, math.sin(e), -math.cos(e)))
        P = lambda t: C + Vector((R * math.cos(t), R * math.sin(t) * math.cos(e), R * math.sin(t) * math.sin(e)))
        tubo([P(i / 400 * 4 * math.pi - .35) + N * 1.25 * (i / 400 - .5) for i in range(401)], .68, acciaio, g)

        def chiave(t, phi, m, off):
            p = P(t)
            phi = math.radians(phi)
            k = Vector((math.cos(phi), math.sin(phi), 0))
            cerchio = lambda r, a0, a1, n: [(r * math.cos(a0 + (a1 - a0) * i / n), r * math.sin(a0 + (a1 - a0) * i / n)) for i in range(n + 1)]
            a = math.asin(3.2 / 10)
            fuori = cerchio(10, a, 2 * math.pi - a, 70) + [(11, -3.2), (13, -3.2), (13, -2.6), (31, -2.6), (34, -.4), (31, 2.4), (29, .9), (27, 3.6), (24.5, 1.2), (22, 2.8), (20, 1), (17.5, 3.8), (15, 2.2), (13, 2.2), (13, 3.2), (11, 3.2)]
            o = piastra(fuori, cerchio(4.8, 0, 2 * math.pi, 56)[:-1], m, g)
            z = P0.z + p.z
            o.location = p + k * off + Vector((0, 0, -.2))
            o.rotation_euler = (0, math.asin(max(0, min(1, (z - 1.1) / 36))), phi)
        if chiavi:
            chiave(math.radians(156), 158, acciaio, -2.5)
            chiave(math.radians(214), 208, mat("ottone", "C2A05E", .28, 1), -3.0)
        bpy.context.view_layer.update()
        return (M @ P0), (M.to_3x3() @ d)

    def legno():
        m = bpy.data.materials.new("legno")
        m.use_nodes = True
        N, L = m.node_tree.nodes, m.node_tree.links
        b = N["Principled BSDF"]
        b.inputs["Roughness"].default_value = .5
        tc, mp, no, r, bu = (N.new(t) for t in ("ShaderNodeTexCoord", "ShaderNodeMapping", "ShaderNodeTexNoise", "ShaderNodeValToRGB", "ShaderNodeBump"))
        mp.inputs["Scale"].default_value = (.006, .11, .1)
        L.new(tc.outputs["Object"], mp.inputs[0])
        for k, v in (("Scale", 1), ("Detail", 9), ("Roughness", .65), ("Distortion", 1.2)):
            no.inputs[k].default_value = v
        L.new(mp.outputs[0], no.inputs["Vector"])
        el = r.color_ramp.elements
        el[0].position, el[0].color, el[1].position, el[1].color = .35, lin("8A5C36"), .68, lin("B98552")
        L.new(no.outputs["Fac"], r.inputs[0])
        L.new(r.outputs[0], b.inputs["Base Color"])
        bu.inputs["Strength"].default_value = .25
        bu.inputs["Distance"].default_value = .3
        L.new(no.outputs["Fac"], bu.inputs["Height"])
        L.new(bu.outputs[0], b.inputs["Normal"])
        return m

    z0 = -.6
    obj("piano", [(-2000, -1500, z0), (2000, -1500, z0), (2000, 2000, z0), (-2000, 2000, z0)], [(0, 1, 2, 3)],
        mat("carta", "E9EDF5", .85) if tipo == "tutti" else legno())

    if tipo == "tutti":
        n = len(pezzi)
        colonne = 1 if n <= 3 else 2 if n <= 12 else 3
        passo_x = max(p["dim"][0] for p in pezzi) + 30
        for i, p in enumerate(pezzi):
            portachiavi(p, ((i % colonne) * passo_x, -(i // colonne) * 34, 0), (-4, 3, 2, -3, 4, -2)[i % 6], False)
    else:
        foro, d = portachiavi(pezzi[0], (0, 0, 0), -7, True)

    bpy.context.view_layer.update()
    cam = bpy.data.cameras.new("c")
    co = bpy.data.objects.new("c", cam)
    S.collection.objects.link(co)
    S.camera = co
    dg = bpy.context.evaluated_depsgraph_get()
    punti = []
    for o in S.collection.objects:
        if o.type in ("MESH", "CURVE") and o.name != "piano":
            e = o.evaluated_get(dg)
            punti += [e.matrix_world @ Vector(c) for c in e.bound_box]
    centro = Vector([(min(p[i] for p in punti) + max(p[i] for p in punti)) / 2 for i in range(3)])
    if tipo == "strati":
        mira = foro - d * 12
        mira.z = 2
        lato = -1 if d.x <= 0 else 1
        cam.lens, f_stop = 76, 3.0
        pos = mira + Vector((lato * 20, -115, 54))
    else:
        mira = centro
        cam.lens, f_stop = (60, 9.0) if tipo == "tutti" else (65, 3.2)
        verso = Vector((0, -215, 315)) if tipo == "tutti" else Vector((0, -165, 138))
        verso.normalize()
        rot = (-verso).to_track_quat("-Z", "Y").to_matrix()
        destra, su, avanti = rot.col[0], rot.col[1], -rot.col[2]
        th = 18 / cam.lens
        tv = th * H / W
        D = max(max(abs((p - mira).dot(destra)) / (th * .82) - (p - mira).dot(avanti),
                    abs((p - mira).dot(su)) / (tv * .68) - (p - mira).dot(avanti)) for p in punti)
        pos = mira + verso * max(D, 150)
    co.location = pos
    co.rotation_euler = (mira - pos).to_track_quat("-Z", "Y").to_euler()
    cam.dof.use_dof = True
    cam.dof.focus_distance = (mira - pos).length
    cam.dof.aperture_fstop = f_stop / 30

    mondo = bpy.data.worlds.new("w")
    S.world = mondo
    mondo.use_nodes = True
    bg = mondo.node_tree.nodes["Background"]
    bg.inputs[0].default_value = (.75, .8, .9, 1)
    bg.inputs[1].default_value = .45
    sole = bpy.data.lights.new("s", "SUN")
    sole.energy, sole.color, sole.angle = 3.2, (1, .93, .83), math.radians(12)
    so = bpy.data.objects.new("s", sole)
    S.collection.objects.link(so)
    so.rotation_euler = (math.radians(48), math.radians(-38), 0)
    S.render.engine = "CYCLES"
    S.cycles.samples = SAMPLES
    S.cycles.use_denoising = True
    S.render.resolution_x, S.render.resolution_y = W, H
    S.view_settings.view_transform = "AgX"
    S.view_settings.look = "AgX - Medium High Contrast"
    S.view_settings.exposure = .4 if tipo == "tutti" else 0
    S.render.image_settings.file_format = "PNG"
    S.render.filepath = uscita
    bpy.ops.render.render(write_still=True)


# ---------- logo in basso a destra ----------
def con_logo(percorso, logo):
    from PIL import Image, ImageDraw, ImageFilter
    im = Image.open(percorso).convert("RGBA")
    L = logo.crop(logo.getchannel("A").getbbox())
    w = int(W * .19)
    l = L.resize((w, round(w * L.height / L.width)), Image.LANCZOS)
    px, py, m = int(W * .016), int(W * .012), int(W * .028)
    box = (W - m - w - 2 * px, H - m - l.height - 2 * py, W - m, H - m)
    r = (box[3] - box[1]) // 2
    ombra = Image.new("RGBA", im.size)
    ImageDraw.Draw(ombra).rounded_rectangle((box[0], box[1] + 4, box[2], box[3] + 4), r, fill=(0, 0, 0, 70))
    im.alpha_composite(ombra.filter(ImageFilter.GaussianBlur(9)))
    p = Image.new("RGBA", im.size)
    ImageDraw.Draw(p).rounded_rectangle(box, r, fill=(255, 255, 255, 235))
    im.alpha_composite(p)
    im.alpha_composite(l, (box[0] + px, box[1] + py))
    out = io.BytesIO()
    im.convert("RGB").save(out, "JPEG", quality=90)
    return out.getvalue()


def immagini(items):
    """items: [{design, qty}] -> [(nota, visibile, jpeg)]"""
    from PIL import Image
    pezzi = modelli([i["design"] for i in items])
    tutti = [p for p, i in zip(pezzi, items) for _ in range(max(1, int(i.get("qty") or 1)))][:24]
    logo = Image.open(io.BytesIO(urllib.request.urlopen(
        urllib.request.Request(SITE + "/logo-trimmed.png", headers={"User-Agent": "denislab-anteprime"}), timeout=60).read())).convert("RGBA")
    lavori = [(N_CHIAVI, True, "chiavi", [p]) for p in pezzi[:3]]
    lavori.append((N_STRATI, True, "strati", [pezzi[0]]))
    if len(tutti) > 1:
        lavori.append((N_TUTTI, False, "tutti", tutti))
    out = []
    with tempfile.TemporaryDirectory() as d:
        for n, (nota, visibile, tipo, pz) in enumerate(lavori):
            f = os.path.join(d, f"{n}.png")
            scena(tipo, pz, f)
            out.append((nota, visibile, con_logo(f, logo)))
    return out


def lavora(job):
    oid = job["order_id"]
    items = api("/rest/v1/rpc/dl_render_data", {"p_order": oid})
    if not items:
        raise RuntimeError("nessun disegno")
    foto = immagini(items)
    prima = api(f"/rest/v1/dl_order_photos?order_id=eq.{oid}&select=id,path,note")
    for nota, visibile, jpg in foto:
        path = f"{oid}/{uuid.uuid4()}.jpg"
        api("/storage/v1/object/order-gallery/" + path, jpg, "POST", {"Content-Type": "image/jpeg"}, raw=True)
        api("/rest/v1/dl_order_photos", {"order_id": oid, "path": path, "width": W, "height": H, "visible": visibile, "note": nota})
    for r in prima or []:
        if r["note"] in NOTE_VECCHIE:   # le vecchie restano, ma nascoste al cliente
            api(f"/rest/v1/dl_order_photos?id=eq.{r['id']}", {"visible": False}, "PATCH")
        elif r["note"] in (N_CHIAVI, N_STRATI, N_TUTTI):   # rifatte: via quelle di prima
            api(f"/rest/v1/dl_order_photos?id=eq.{r['id']}", method="DELETE")
            api("/storage/v1/object/order-gallery/" + r["path"], method="DELETE")


def richiesta(job):
    """Foto preparate già alla richiesta: quando diventa un ordine sono subito pronte."""
    mid = job["msg_id"]
    items = api("/rest/v1/rpc/dl_render_data_msg", {"p_msg": mid})
    if not items:
        raise RuntimeError("nessun disegno")
    fatte = []
    for nota, visibile, jpg in immagini(items):
        path = f"richieste/{mid}/{uuid.uuid4()}.jpg"
        api("/storage/v1/object/order-gallery/" + path, jpg, "POST", {"Content-Type": "image/jpeg"}, raw=True)
        fatte.append({"path": path, "width": W, "height": H, "visible": visibile, "note": nota})
    return fatte


def richieste():
    coda = api("/rest/v1/dl_request_renders?status=eq.pending&tries=lt.3&select=msg_id,tries&order=updated_at&limit=5")
    for j in coda:
        filtro = f"/rest/v1/dl_request_renders?msg_id=eq.{j['msg_id']}"
        try:
            api(filtro, {"status": "done", "photos": richiesta(j), "error": None}, "PATCH")
        except Exception as e:
            api(filtro, {"tries": j["tries"] + 1, "error": type(e).__name__ + ": " + str(e)[:300], "dispatched_at": None}, "PATCH")
            print("richiesta non riuscita:", type(e).__name__)
    print("richieste", len(coda))


def main():
    coda = api("/rest/v1/dl_render_jobs?status=eq.pending&tries=lt.3&select=order_id,sig,tries&order=updated_at&limit=10")
    if sys.argv[1:] == ["conta"]:
        print(len(coda))
        return
    errori = 0
    for j in coda:
        filtro = f"/rest/v1/dl_render_jobs?order_id=eq.{j['order_id']}&sig=eq.{j['sig']}"
        try:
            lavora(j)
            api(filtro, {"status": "done", "error": None}, "PATCH")
        except Exception as e:
            errori += 1
            testo = type(e).__name__ + ": " + str(e)[:300]
            api(filtro, {"tries": j["tries"] + 1, "error": testo, "dispatched_at": None}, "PATCH")
            print("lavoro non riuscito:", type(e).__name__)
    print("fatti", len(coda) - errori, "errori", errori)
    richieste()


if __name__ == "__main__":
    main()
