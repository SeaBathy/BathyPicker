import com.seabathy.bathypicker.core.AusSeabed;
import com.seabathy.bathypicker.core.Builder;
import com.seabathy.bathypicker.core.Fallback;
import com.seabathy.bathypicker.core.Job;
import com.seabathy.bathypicker.core.Planner;
import com.seabathy.bathypicker.core.TileSource;

import java.io.File;
import java.io.IOException;
import java.io.InterruptedIOException;
import java.io.RandomAccessFile;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Checks for building from AusSeabed when IMAS's server is down (Fallback, AusSeabed), as the
 * SeaBathy app's AusSeabedTest and HighDetailServerDownTest. Run from android/:
 *   java -cp build/test FallbackTest            (offline)
 *   java -Dlive=true -cp build/test FallbackTest (also builds two real boxes from AusSeabed, a few MB)
 */
public class FallbackTest {
    private static int failed, passed;

    public static void main(String[] a) throws Exception {
        serverDownOnlyForImasFailing();
        listHasTheNationalModelRegionalModelsAndSurveys();
        monkeyMiaGetsTheNationalModelUnderTheSharkBaySurvey();
        detailIsTenMetresUnlessTheSizeLimitNeedsCoarser();
        standInPlanForThePage();
        if (Boolean.getBoolean("live")) liveBuildsMonkeyMiaAndHobart();
        System.out.println(passed + " checks passed, " + failed + " failed");
        System.exit(failed == 0 ? 0 : 1);
    }

    private static void check(boolean ok, String what) {
        if (ok) {
            passed++;
        } else {
            failed++;
            System.out.println("FAILED: " + what);
        }
    }

    private static AusSeabed.Sources sources() throws IOException {
        return AusSeabed.parse(new String(Files.readAllBytes(new File(System.getProperty("ausseabed", "../catalogue/ausseabed.json")).toPath()),
                StandardCharsets.UTF_8));
    }

    private static final double[] MONKEY_MIA = {113.70, -25.82, 113.78, -25.74};
    private static final double[] HOBART = {147.30, -43.10, 147.45, -42.95};

    static void serverDownOnlyForImasFailing() {
        check(Fallback.serverDown(new IOException("HTTP 403 from data.imas.utas.edu.au")), "403");
        check(Fallback.serverDown(new IOException("HTTP 404 from data.imas.utas.edu.au")), "404");
        check(Fallback.serverDown(new IOException("Could not read 01_shallow_bathy.tif from IMAS (HTTP 403 from data.imas.utas.edu.au). "
                + "Check your internet connection.")), "the size check's message");
        check(Fallback.serverDown(new IOException("Couldn't read 01_shallow_bathy.tif: HTTP 500 from geoserver.imas.utas.edu.au")), "500");
        check(Fallback.serverDown(new IOException("Can't reach data.imas.utas.edu.au. Check the phone's internet connection.")), "can't reach");
        // Wrapped, as the engine's worker threads pass it on.
        check(Fallback.serverDown(new RuntimeException("build failed", new IOException("HTTP 503 from data.imas.utas.edu.au"))), "wrapped 503");
        check(Fallback.serverDown(new SocketTimeoutException("connect timed out to data.imas.utas.edu.au")), "timeout");

        check(!Fallback.serverDown(new IOException("No high-detail depths for this area.")), "other error");
        check(!Fallback.serverDown(new IOException("HTTP 403 from ausseabed-public-bathymetry.s3.ap-southeast-2.amazonaws.com")), "AusSeabed 403");
        check(!Fallback.serverDown(new IOException("The phone ran out of memory. Try a smaller box or coarser detail.")), "memory");
        check(!Fallback.serverDown(new IOException("HTTP 416 from data.imas.utas.edu.au")), "416");
        check(!Fallback.serverDown(new InterruptedIOException("Cancelled")), "Cancel");

        check(Fallback.reason(new IOException("Could not read 01_shallow_bathy.tif from IMAS (HTTP 403 from data.imas.utas.edu.au). "
                + "Check your internet connection.")).equals("HTTP 403 from data.imas.utas.edu.au"), "reason");
        check(!Fallback.offline(new IOException("HTTP 403 from data.imas.utas.edu.au")), "a refusal isn't being offline");
        check(Fallback.reason(new IOException("Can't reach data.imas.utas.edu.au. Check the phone's internet connection."))
                .equals("Can't reach data.imas.utas.edu.au"), "reason, can't reach");
    }

    static void listHasTheNationalModelRegionalModelsAndSurveys() throws IOException {
        AusSeabed.Sources s = sources();
        check(s.wcs.startsWith("https://warehouse.ausseabed.gov.au/"), "warehouse address");
        long bases = 0;
        boolean regional30 = false, compilation50 = false;
        for (AusSeabed.Layer m : s.models) {
            if ("base".equals(m.g)) bases++;
            if ("regional".equals(m.g) && m.res == 30) regional30 = true;
            // GA's national 50 m compilation stays out (ship-track streaks and wrong values near the coast).
            if (m.name.contains("national multibeam compilation")) compilation50 = true;
        }
        check(bases == 1, "one national model");
        check(regional30, "30 m regional models");
        check(s.surveys.size() > 300, "the surveys");
        check(!compilation50, "no national 50 m compilation");
    }

    static void monkeyMiaGetsTheNationalModelUnderTheSharkBaySurvey() throws IOException {
        List<AusSeabed.Layer> got = AusSeabed.choose(sources(), MONKEY_MIA);
        check("base".equals(got.get(0).g), "national model at the bottom");
        boolean sharkBay = false;
        double last = Double.MAX_VALUE;
        boolean ordered = true;
        for (AusSeabed.Layer l : got) {
            if (l.url != null && l.url.contains("20170029S_SharkBay")) sharkBay = true;
            if (!"surveys".equals(l.g)) continue;
            if (l.res > last) ordered = false;   // laid bottom first: surveys coarsest first
            last = l.res;
        }
        check(sharkBay, "Shark Bay survey");
        check(ordered, "surveys coarsest first");
    }

    static void detailIsTenMetresUnlessTheSizeLimitNeedsCoarser() {
        check(Math.abs(AusSeabed.resolution(HOBART, 500.0 * 1048576) - 10.0) < 0.01, "10 m");
        check(AusSeabed.resolution(new double[]{146.0, -44.0, 147.0, -43.0}, 100.0 * 1048576) > 10, "coarser for a big box");
    }

    static void standInPlanForThePage() throws IOException {
        AusSeabed.Sources src = sources();
        Planner.Params p = Planner.parse(new double[]{148.95, -20.30, 149.05, -20.22}, null, "albers", "auto", "auto");
        Planner.Plan plan = Fallback.plan(src, p, null, 3.0, 50L << 30, "Download/BathyPicker", "HTTP 403 from data.imas.utas.edu.au");
        Map<String, Object> j = plan.json;
        check(Fallback.isFallback(plan), "marked as AusSeabed");
        check(Boolean.TRUE.equals(j.get("ok")), "ok: " + j.get("errors"));
        check(plan.crs.equals("wgs84") && plan.resM == 10, "WGS84 at 10 m");
        check(plan.filename.startsWith("AusSeabed-bathymetry_20.30S-20.22S_148.95E-149.05E_10m_"), "file name " + plan.filename);
        for (String k : new String[]{"box_km", "res_m", "res_note", "output_px", "crs_label", "est_bytes", "format", "out_dir", "warnings"})
            check(j.containsKey(k), "the page needs " + k);
        check(String.valueOf(j.get("warnings")).contains("HTTP 403 from data.imas.utas.edu.au"), "says why");
        // A build checked with IMAS keeps its detail.
        check(Fallback.plan(src, p, 25.0, 3.0, -1, "x", null).resM == 25, "the checked detail");
        // Asked-for metres, and the size limit.
        Planner.Params two = Planner.parse(new double[]{148.0, -21.0, 150.0, -19.0}, null, "wgs84", "2", "auto");
        check(!Boolean.TRUE.equals(Fallback.plan(src, two, null, 3.0, -1, "x", null).json.get("ok")), "over the limit");
        // Outside AusSeabed's area (the middle of the Pacific).
        Planner.Params far = Planner.parse(new double[]{-150.0, -10.0, -149.9, -9.9}, null, "wgs84", "auto", "auto");
        check(!Boolean.TRUE.equals(Fallback.plan(src, far, null, 3.0, -1, "x", null).json.get("ok")), "outside the EEZ");
    }

    /** Real builds from AusSeabed's servers: -Dlive=true (downloads a few megabytes). */
    static void liveBuildsMonkeyMiaAndHobart() throws Exception {
        AusSeabed.Sources src = sources();
        ExecutorService net = Executors.newFixedThreadPool(8);
        ExecutorService workers = Executors.newFixedThreadPool(4);
        try {
            for (double[] box : new double[][]{MONKEY_MIA, HOBART}) {
                File work = Files.createTempDirectory("aus").toFile();
                File out = new File(work, "out.tif");
                Job job = new Job();
                check(job.start(), "job starts");
                Planner.Plan stand = Fallback.plan(src, Planner.parse(box, null, "wgs84", "auto", "auto"), null, 3.0, -1, "x", null);
                TileSource tiles = new TileSource(net, 256L << 20);
                AusSeabed.Prepared prep = Fallback.prepare(src, stand, work, net, job, tiles.bytesDownloaded);
                Builder builder;
                Map<String, Object> r;
                try (RandomAccessFile raf = new RandomAccessFile(out, "rw")) {
                    builder = new Builder(prep.plan, job, tiles, workers);
                    builder.workDir = work;
                    r = Fallback.result(builder.run(raf.getChannel(), raf.getChannel()), prep, builder.layerPixels);
                } finally {
                    prep.cleanup();
                }
                long surveyPx = 0;
                for (Map.Entry<String, Long> e : builder.layerPixels.entrySet()) {
                    AusSeabed.Layer l = prep.byId.get(e.getKey());
                    if (l != null && "surveys".equals(l.g)) surveyPx += e.getValue();
                }
                String credits = Fallback.credits(prep, builder.layerPixels, out.getName(), "test");
                System.out.printf("%s: %d bytes at %s m, depths %s to %s, base %d px, survey %d px%n", java.util.Arrays.toString(box),
                        out.length(), r.get("res_m"), r.get("min"), r.get("max"), builder.basePixels, surveyPx);
                check(out.length() > 100_000, "a real file");
                check(surveyPx > 0, "the surveys gave something");
                check(((Number) r.get("min")).doubleValue() < -5, "depths");
                check(credits.contains(AusSeabed.CREDIT_MODEL) && credits.contains(AusSeabed.CREDIT_SURVEY)
                        && credits.contains("warehouse.ausseabed.gov.au"), "credits");
                for (File f : work.listFiles()) f.delete();
                work.delete();
            }
        } finally {
            net.shutdownNow();
            workers.shutdownNow();
        }
    }
}
