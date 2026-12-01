package com.seabathy.bathypicker.core;

import java.io.File;
import java.io.IOException;
import java.io.InterruptedIOException;
import java.net.SocketTimeoutException;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Date;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.atomic.AtomicLong;
import java.util.regex.Pattern;

/**
 * BathyPicker's own (not in SeaBathy's copy of this package): when IMAS's server isn't sending
 * its composite (it refused everyone from 25 November 2026), the box is put together from
 * AusSeabed instead, as the SeaBathy app does (AusSeabed.java): Geoscience Australia's national
 * and regional depth models with the AusSeabed surveys on top, in WGS84 lat/long.
 *
 * Used twice: when the size check can't read IMAS's headers (plan), and when a build that was
 * checked with IMAS fails because IMAS stopped answering (the caller starts again with plan and
 * prepare). Never on Cancel, a phone without internet that isn't IMAS's fault, or any other error.
 */
public final class Fallback {
    private Fallback() {}

    /** Shown while the AusSeabed version starts. */
    public static final String STAGE = "IMAS's server isn't sending depths, so they're being put together from AusSeabed…";
    /** Put in the plan's json ("source"), so the build goes straight to AusSeabed. */
    public static final String SOURCE = "ausseabed";
    static final String PREFIX = "AusSeabed-bathymetry_";

    private static final Pattern SERVER_FAILED =
            Pattern.compile("HTTP (40[1349]|410|5\\d\\d) from |Can't reach |timed out|Connection reset", Pattern.CASE_INSENSITIVE);

    /**
     * True when error is IMAS's server refusing, failing or no longer holding the files (a
     * 401/403/404/409/410, a 5xx, no answer), not the box, the plan or a Cancel. The same rule as
     * the SeaBathy app's HighDetailDepths.serverDown.
     */
    public static boolean serverDown(Throwable error) {
        if (error instanceof InterruptedIOException && !(error instanceof SocketTimeoutException)) return false;  // Cancel
        Throwable e = error;
        for (int i = 0; e != null && i < 8; i++, e = e.getCause()) {
            String m = e.getMessage() == null ? "" : e.getMessage();
            if (m.toLowerCase(Locale.ROOT).contains("imas.utas.edu.au") && SERVER_FAILED.matcher(m).find()) return true;
        }
        return false;
    }

    private static final Pattern REASON =
            Pattern.compile("HTTP \\d{3} from [\\w.-]*\\w|Can't reach [\\w.-]*\\w|[\\w ]*timed out|Connection reset", Pattern.CASE_INSENSITIVE);

    /** What IMAS's server did, in a few words ("HTTP 403 from data.imas.utas.edu.au"), for the page; "" if not known. */
    public static String reason(Throwable error) {
        Throwable e = error;
        for (int i = 0; e != null && i < 8; i++, e = e.getCause()) {
            String m = e.getMessage() == null ? "" : e.getMessage();
            if (!m.toLowerCase(Locale.ROOT).contains("imas.utas.edu.au")) continue;
            java.util.regex.Matcher k = REASON.matcher(m);
            if (k.find()) return k.group().trim();
        }
        return "";
    }

    /**
     * IMAS couldn't be reached because nothing can be (the phone has no internet): the error is
     * IMAS's host not found, and AusSeabed's warehouse can't be found either. Then the error is
     * shown as it is, not built around.
     */
    public static boolean offline(Throwable error) {
        if (!reason(error).startsWith("Can't reach")) return false;
        try {
            java.net.InetAddress.getByName(WAREHOUSE_HOST);
            return false;
        } catch (java.net.UnknownHostException e) {
            return true;
        } catch (RuntimeException e) {
            return false;
        }
    }

    static final String WAREHOUSE_HOST = "warehouse.ausseabed.gov.au";

    /** The plan was made by plan() below: build it from AusSeabed, not IMAS. */
    public static boolean isFallback(Planner.Plan plan) {
        return plan != null && plan.json != null && SOURCE.equals(plan.json.get("source"));
    }

    /**
     * The stand-in for Planner.assess when IMAS is down, made without the network: the box at the
     * detail asked for (auto and finest: 10 m, as IMAS's composite is on the shelf, coarser only to
     * keep within the size limit), or at resM when a build checked with IMAS has to start again.
     * Its json is shaped like assess's for the page, with "source": "ausseabed".
     */
    public static Planner.Plan plan(AusSeabed.Sources src, Planner.Params p, Double resM, double maxGb, long freeBytes,
                                    String outDirLabel, String why) {
        double[] bbox = p.bbox();
        double cap = maxGb * Planner.GB;
        double res;
        String note;
        if (resM != null) {
            res = resM;
            note = "As checked.";
        } else if (p.resolution.equals("auto") || p.resolution.equals("finest")) {
            res = AusSeabed.resolution(bbox, cap);
            note = res <= 10 ? "10 m, the detail of IMAS's composite on the shelf." : "Coarser than 10 m to keep within the size limit.";
        } else {
            res = Double.parseDouble(p.resolution);
            note = "As requested.";
        }
        long[] px = Planner.outputPixels(bbox, res, "wgs84");
        long est = px[0] * px[1] * 4;
        double[] bm = Planner.boxMetres(bbox);

        Planner.Plan plan = new Planner.Plan();
        plan.p = p;
        plan.crs = "wgs84";
        plan.resM = res;
        plan.capBytes = cap;
        plan.estBytes = est;
        plan.blend = true;
        plan.filename = filename(bbox, res);
        List<String> errors = new ArrayList<>(), warnings = new ArrayList<>();
        warnings.add("IMAS's server isn't sending depths just now" + (why == null || why.isEmpty() ? "" : " (" + why + ")")
                + ", so this box will be put together from AusSeabed: Geoscience Australia's depth models with the AusSeabed "
                + "surveys on top, blended at their edges. It's saved in WGS84 lat/long, and the depth layer, survey, "
                + "resampling and coordinate choices don't apply to it.");
        boolean covered = false;
        for (AusSeabed.Layer L : AusSeabed.choose(src, bbox)) if ("base".equals(L.g)) covered = true;
        if (!covered) errors.add("This box is outside the area AusSeabed covers (Australia's exclusive economic zone).");
        if (est > cap)
            errors.add("About " + Planner.fmtBytes(est) + " is over the " + Planner.g(maxGb) + " GB limit. Pick a smaller box or a coarser resolution.");
        // The file and its overviews, three working copies while blending, and AusSeabed's cuts for the box.
        double need = est * 0.7 + 3.0 * est + est;
        if (freeBytes >= 0) {
            if (freeBytes < need)
                errors.add("Not enough free space on this phone (" + Planner.fmtBytes(freeBytes) + " free, roughly "
                        + Planner.fmtBytes(need) + " needed, including working space).");
            else if (freeBytes < need + est * 0.5)
                warnings.add("Storage space is tight on this phone (" + Planner.fmtBytes(freeBytes) + " free).");
        }
        warnings.add("Only seafloor inside Australian waters has data. Land and other countries' waters stay empty (NoData).");

        Map<String, Object> out = new LinkedHashMap<>();
        plan.json = out;
        out.put("source", SOURCE);
        out.put("ok", errors.isEmpty());
        out.put("errors", errors);
        out.put("warnings", warnings);
        out.put("surveys", new ArrayList<>());
        out.put("bbox", Arrays.asList(bbox[0], bbox[1], bbox[2], bbox[3]));
        out.put("box_km", Arrays.asList(Math.round(bm[0] / 100) / 10.0, Math.round(bm[1] / 100) / 10.0));
        out.put("crs", "wgs84");
        out.put("crs_label", Planner.crsLabel("wgs84"));
        out.put("res_m", res == Math.rint(res) ? (Object) (long) res : (Object) res);
        out.put("res_note", note);
        out.put("output_px", Arrays.asList(px[0], px[1]));
        out.put("est_bytes", est);
        out.put("cap_bytes", cap);
        out.put("free_bytes", freeBytes);
        out.put("format", Planner.FORMAT);
        out.put("filename", plan.filename);
        out.put("out_dir", outDirLabel);
        return plan;
    }

    /** The file name: as the IMAS one, but saying where the depths came from. */
    static String filename(double[] bbox, double resM) {
        return Planner.makeFilename(bbox, resM, "wgs84", 0).replaceFirst("^IMAS-bathymetry_", PREFIX);
    }

    /**
     * Downloads AusSeabed's cuts for the box and reads the survey files' headers (AusSeabed.prepare):
     * the Builder's plan, under stand's file name. Call cleanup() on it when the build ends.
     */
    public static AusSeabed.Prepared prepare(AusSeabed.Sources src, Planner.Plan stand, File workDir, ExecutorService net, Job job,
                                             AtomicLong downloaded) throws IOException {
        job.add(STAGE);
        job.progress(0, STAGE);
        if (!workDir.isDirectory() && !workDir.mkdirs()) throw new IOException("Couldn't make the working folder " + workDir);
        // The folder is this build's own (one build at a time): cuts left by a build that never ended go now.
        File[] old = workDir.listFiles();
        if (old != null) for (File f : old) if (f.getName().startsWith("aus-")) f.delete();
        AusSeabed.Prepared prep = AusSeabed.prepare(src, stand.p.bbox(), stand.resM, workDir, World.HTTP, net, job, downloaded);
        prep.plan.filename = stand.filename;
        return prep;
    }

    /** The Builder's result for the page: the layers that filled part of the file, and where they came from. */
    public static Map<String, Object> result(Map<String, Object> r, AusSeabed.Prepared prep, Map<String, Long> layerPixels) {
        java.util.Set<String> used = new java.util.LinkedHashSet<>();
        for (Surveys.Survey s : prep.plan.chosen) {
            Long n = layerPixels.get(s.id);
            if (n == null || n > 0) used.add(s.name);
        }
        r.put("surveys_used", new ArrayList<Object>(used));
        r.put("source", SOURCE);
        r.put("credit", AusSeabed.creditLine(prep, layerPixels));
        return r;
    }

    /** The _sources.txt for an AusSeabed build: the same header as Credits.text, then AusSeabed's credits. */
    public static String credits(AusSeabed.Prepared prep, Map<String, Long> layerPixels, String finalName, String appVersion) {
        String body = AusSeabed.creditsText(prep, layerPixels, finalName, "BathyPicker for Android " + appVersion);
        // creditsText starts with the name and a "Made with" line: the same two lines as Credits.text instead.
        String[] parts = body.split("\n", 3);
        List<String> lines = new ArrayList<>();
        lines.add("Sources for " + finalName);
        lines.add("Made with BathyPicker for Android " + appVersion + " on "
                + new SimpleDateFormat("yyyy-MM-dd", Locale.ROOT).format(new Date()) + ". Not for navigation.");
        lines.add("Credit line: " + AusSeabed.creditLine(prep, layerPixels));
        return String.join("\n", lines) + "\n" + (parts.length == 3 ? parts[2] : body);
    }
}
