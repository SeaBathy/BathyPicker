import com.seabathy.bathypicker.core.AusSeabed;
import com.seabathy.bathypicker.core.Builder;
import com.seabathy.bathypicker.core.Fallback;
import com.seabathy.bathypicker.core.Catalog;
import com.seabathy.bathypicker.core.Job;
import com.seabathy.bathypicker.core.Planner;
import com.seabathy.bathypicker.core.TileSource;
import com.seabathy.bathypicker.core.Surveys;
import com.seabathy.bathypicker.core.Credits;

import java.io.File;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.channels.FileChannel;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Runs the phone's build engine on a desktop JVM, for checking it against gdalwarp.
 * java -cp build/test DesktopBuild W S E N RES CRS RESAMPLING ZONES|all OUT.tif
 * Prints the gdalwarp grid it chose and the result.
 *
 * As the app, it builds from AusSeabed when IMAS's server is down (Fallback), reading the list
 * from -Dausseabed=../catalogue/ausseabed.json. To try that while IMAS works: -Dimas=check acts as if
 * the size check got HTTP 403 from IMAS; -Dimas=build checks with IMAS, then points the IMAS
 * files at an address that isn't there, so the build gets a real HTTP 404 from IMAS's server.
 */
public class DesktopBuild {
    public static void main(String[] a) throws Exception {
        try { run(a); } catch (Throwable t) { t.printStackTrace(); System.exit(2); }
        System.exit(0);
    }

    static void run(String[] a) throws Exception {
        if (System.getProperty("ovr") != null) Builder.forceLevel = Integer.parseInt(System.getProperty("ovr"));
        double[] bbox = {Double.parseDouble(a[0]), Double.parseDouble(a[1]), Double.parseDouble(a[2]), Double.parseDouble(a[3])};
        List<String> zones = a[7].equals("all") ? null : Arrays.asList(a[7].split(","));
        ExecutorService net = Executors.newFixedThreadPool(8);
        ExecutorService work = Executors.newFixedThreadPool(4);
        Catalog cat = new Catalog(net);
        Job job = new Job();
        // Surveys: -Dcatalogue=surveys.json [-Dsurveys=default|none] [-Dblend=false] [-Dbase=false] [-Dorder=id,id] [-Dprefs=id:1,id:0]
        Surveys surveys = null;
        if (System.getProperty("catalogue") != null) {
            surveys = Surveys.parse(new String(java.nio.file.Files.readAllBytes(new File(System.getProperty("catalogue")).toPath()),
                    java.nio.charset.StandardCharsets.UTF_8), "file");
            if (surveys == null) throw new IllegalArgumentException("Not a survey catalogue: " + System.getProperty("catalogue"));
        }
        java.util.Map<String, Boolean> prefs = new java.util.HashMap<>();
        if (System.getProperty("prefs") != null) {
            for (String kv : System.getProperty("prefs").split(",")) {
                String[] p2 = kv.split(":");
                prefs.put(p2[0], p2[1].equals("1"));
            }
        }
        List<String> order = System.getProperty("order") == null ? null : Arrays.asList(System.getProperty("order").split(","));
        Planner.Params p = Planner.parse(bbox, zones, !"false".equals(System.getProperty("base")), a[5], a[4], a[6],
                System.getProperty("surveys", surveys == null ? "none" : "default"), prefs, order, !"false".equals(System.getProperty("blend")));
        long free = new File(a[8]).getAbsoluteFile().getParentFile().getUsableSpace();
        String imas = System.getProperty("imas", "");
        Planner.Plan plan;
        try {
            if (imas.equals("check"))
                throw new java.io.IOException("Could not read 01_shallow_bathy.tif from IMAS (HTTP 403 from data.imas.utas.edu.au). Check your internet connection.");
            plan = Planner.assess(p, cat, surveys, 3.0, free, "here", job);
        } catch (java.io.IOException e) {
            if (!Fallback.serverDown(e)) throw e;
            System.out.println("IMAS down at the check: " + e.getMessage());
            plan = Fallback.plan(ausSeabed(), p, null, 3.0, free, "here", Fallback.reason(e));
        }
        System.out.println("assess: " + plan.json);
        if (!(Boolean) plan.json.get("ok")) System.exit(1);
        if (imas.equals("build")) for (Catalog.Info info : plan.orderInfo) breakUrl(info.tiff);
        job.start();
        TileSource src = new TileSource(net, Math.max(48L << 20, Runtime.getRuntime().maxMemory() / 3));
        long t0 = System.currentTimeMillis();
        Map<String, Object> r = null;
        if (!Fallback.isFallback(plan)) {
            try {
                r = build(new Builder(plan, job, src, work), a[8], job);
                Files.write(new File(a[8].replaceAll("\\.tif$", "") + "_sources.txt").toPath(),
                        Credits.text(plan, new File(a[8]).getName(), "test").getBytes(StandardCharsets.UTF_8));
            } catch (Exception e) {
                if (job.cancelled() || !Fallback.serverDown(e)) throw e;
                System.out.println("IMAS failed during the build: " + e.getMessage());
                job.add("IMAS's server failed: " + e.getMessage());
                plan = Fallback.plan(ausSeabed(), p, plan.resM, 3.0, -1, "here", null);
                if (!(Boolean) plan.json.get("ok")) throw new java.io.IOException(e.getMessage() + " " + plan.json.get("errors"), e);
            }
        }
        if (r == null) {
            File workDir = new File(new File(a[8]).getAbsoluteFile().getParentFile(), "ausseabed-work");
            AusSeabed.Prepared prep = Fallback.prepare(ausSeabed(), plan, workDir, net, job, src.bytesDownloaded);
            try {
                Builder b = new Builder(prep.plan, job, src, work);
                b.workDir = workDir;
                r = Fallback.result(build(b, a[8], job), prep, b.layerPixels);
                Files.write(new File(a[8].replaceAll("\\.tif$", "") + "_sources.txt").toPath(),
                        Fallback.credits(prep, b.layerPixels, new File(a[8]).getName(), "test").getBytes(StandardCharsets.UTF_8));
            } finally {
                prep.cleanup();
            }
        }
        job.done(r);
        System.out.println("result: " + r);
        System.out.println("log: " + job.snapshot().get("log"));
        System.out.printf("seconds: %.1f%n", (System.currentTimeMillis() - t0) / 1000.0);
        net.shutdownNow();
        work.shutdownNow();
    }

    static AusSeabed.Sources ausSeabed() throws java.io.IOException {
        return AusSeabed.parse(new String(Files.readAllBytes(new File(System.getProperty("ausseabed", "../catalogue/ausseabed.json")).toPath()),
                StandardCharsets.UTF_8));
    }

    /** For -Dimas=build: the zone file's address made one that IMAS's server answers 404 for. */
    static void breakUrl(com.seabathy.bathypicker.core.RemoteTiff t) throws Exception {
        java.lang.reflect.Field f = com.seabathy.bathypicker.core.RemoteTiff.class.getDeclaredField("url");
        f.setAccessible(true);
        f.set(t, Catalog.BASE_URL + "not-here/" + t.url.substring(t.url.lastIndexOf('/') + 1));
    }

    static Map<String, Object> build(Builder b, String out, Job job) throws Exception {
        new File(out).delete();
        try (RandomAccessFile raf = new RandomAccessFile(out, "rw")) {
            FileChannel ch = raf.getChannel();
            Thread mon = new Thread(() -> {
                while (job.running()) {
                    System.out.printf("  %.0f%% %s%n", job.percent(), job.stage());
                    try { Thread.sleep(3000); } catch (InterruptedException e) { return; }
                }
            });
            mon.setDaemon(true);
            mon.start();
            try {
                return b.run(ch, ch);
            } finally {
                mon.interrupt();
            }
        }
    }
}
