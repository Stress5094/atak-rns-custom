package io.github.stress5094.customrnsbridge

import android.Manifest
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.hardware.usb.UsbManager
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.ColorDrawable
import android.graphics.drawable.GradientDrawable
import android.location.Location
import android.location.LocationManager
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.AutomaticGainControl
import android.media.audiofx.NoiseSuppressor
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.text.InputType
import android.util.Log
import android.view.Gravity
import android.view.Menu
import android.view.MenuItem
import android.view.View
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AlertDialog
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import com.chaquo.python.Python
import org.json.JSONArray
import com.hoho.android.usbserial.driver.UsbSerialProber
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors

/**
 * Live status screen: what this node is, whether the radio and ATAK are up,
 * which peers are currently reachable, and whether any one-shot message failed
 * to get through.
 *
 * The peer list is driven by the beacon `rns_bridge.py` broadcasts every 15s
 * on the same RNS destination real CoT uses. That matters for what this screen
 * actually means: a peer showing CONNECTED is not a guess from configuration,
 * it is proof that a packet crossed the air from that device within the last
 * 45 seconds, over exactly the path CoT depends on.
 *
 * Status is pulled from Python via Chaquopy rather than pushed, because the
 * bridge has no reason to know a UI exists -- it keeps running identically
 * whether or not this Activity is alive, which is the whole point of it being
 * a foreground service.
 */
class MainActivity : AppCompatActivity() {
    // Status colours from resources, so the dark theme (values-night) and the
    // 4.5:1 contrast rule hold: green / amber / red / grey, each with its tile.
    private val COLOR_UP by lazy { getColor(R.color.status_good) }
    private val COLOR_DOWN by lazy { getColor(R.color.status_bad) }
    private val COLOR_IDLE by lazy { getColor(R.color.status_idle) }
    private val COLOR_HEADING by lazy { getColor(R.color.status_heading) }
    private val COLOR_WARN by lazy { getColor(R.color.status_warn) }
    private val TINT_UP by lazy { getColor(R.color.status_good_container) }
    private val TINT_WARN by lazy { getColor(R.color.status_warn_container) }
    private val TINT_DOWN by lazy { getColor(R.color.status_bad_container) }
    private val TINT_TILE by lazy { getColor(R.color.status_tile) }


    companion object {
        /** The main screen while it is showing, for settings offers that
         *  arrive over WiFi (SettingsShareUi.onEvent). Null otherwise. */
        @Volatile var visible: MainActivity? = null

        /** Where the setup guide asks the main screen to open after it closes:
         *  "network" (Network settings), "scan" (the settings QR scanner), or
         *  "share" (the Share tab). */
        const val EXTRA_OPEN = "io.github.stress5094.customrnsbridge.OPEN"

        /** The same request when the guide was opened from Advanced and is
         *  merely finishing back onto an existing main screen, where there is
         *  no new Intent to carry it. */
        @Volatile var pendingOpen: String? = null

        /** How long Quit waits for the services' onDestroy (which unkeys PTT) before
         *  ending the process. See quitApp(). */
        private const val QUIT_GRACE_MS = 1500L

        private const val TAG = "MainActivity"
        private const val REFRESH_MS = 2000L

        private const val REQ_BLUETOOTH = 41
        // 42 and 43 were the removed FM receive tests' microphone-permission
        // requests. NOT REUSED: an in-flight request from a pre-2026-10-01
        // build could still deliver against either code, and a result
        // delivered to the wrong handler is a permission silently treated as
        // granted or denied. 44 is the FM link's own.
        private const val REQ_RECORD_AUDIO_FM = 44
        // The Coverage tab's location permission. A fresh number, same "never
        // reuse" rule as above.
        private const val REQ_LOCATION = 45
        // Notifications (Android 13+). Same "never reuse" rule.
        private const val REQ_NOTIFICATIONS = 46

        // Action-bar search. A plain menu item rather than a SearchView: the
        // results list needs more room than the action bar gives it, and a
        // dialog can show where each setting lives.
        private const val MENU_SEARCH = 9001

        // Coverage following: recompute after this much movement. Smaller is
        // just churn -- the result is a 2 km picture and a fix wanders ~10 m.
        private const val FOLLOW_RECOMPUTE_M = 100f
        private const val FOLLOW_MIN_TIME_MS = 5_000L
        private const val FOLLOW_MIN_DISTANCE_M = 20f
        private const val PEER_REFRESH_MS = 15_000L

        // Thresholds are the ones the 2026-08-16 stress bench measured, not
        // taste. Airtime: the channel saturates near 32% and delivery collapses
        // there. WAITING is DEFAULT_CONGESTION_INFLIGHT -- every healthy load
        // step peaked at one message in flight and every collapsed one sat at
        // 21+, so a red tile means the node is now suppressing its own retries.
        // Keeping these in step with reliable.py is the point; a screen that
        // calls a node healthy while the code is backing off is worse than no
        // screen.
        //
        // SNR IS NOT FROM THAT BENCH, which ran at 12.5-14 dB throughout and
        // could not have measured a signal threshold. It was 10/3 until
        // 2026-10-14, which graded the desk Meshtastic link (~6 dB) as weak.
        // Now 0/-7, chosen against the one real-distance reading there is: the
        // 2026-08-21 drive decoded a beacon at -11.25 dB on SF8 (the bench notes).
        // Still not a measured threshold, and one figure for every preset --
        // SF8's floor is ~-10 dB, Long Fast's (SF11) ~-17.5. mesh_view.py holds
        // the same numbers and a test keeps the two equal.
        private const val AIRTIME_WARN = 10.0
        private const val AIRTIME_BAD = 25.0
        private const val WAITING_WARN = 2
        private const val WAITING_BAD = 4
        private const val SNR_WARN = 0.0
        private const val SNR_BAD = -7.0

        private const val STATE_UP = 0
        private const val STATE_WARN = 1
        private const val STATE_DOWN = 2

        private const val WRAP = LinearLayout.LayoutParams.WRAP_CONTENT

        // Must match mesh.MISMATCH_THRESHOLD. One rejection is noise; two in a
        // row with nothing decrypting between them is a key that disagrees.
        private const val MISMATCH_FRAMES = 2
    }

    // Survives the 2 s status refresh, which rebuilds localBox from scratch.
    private var diagnosticsOpen = false

    private val handler = Handler(Looper.getMainLooper())

    // Settings sharing (the settings-sharing notes). The scanner is registered
    // here, at construction: an activity-result launcher registered later
    // than onCreate throws.
    private val qrScan = registerForActivityResult(com.journeyapps.barcodescanner.ScanContract()) { r ->
        r.contents?.let { shareUi.onScanned(it) }
    }
    private val flashUi: TrackerSetupUi by lazy { TrackerSetupUi(this) }

    private val shareUi: SettingsShareUi by lazy {
        SettingsShareUi(this, handler) {
            qrScan.launch(com.journeyapps.barcodescanner.ScanOptions()
                .setDesiredBarcodeFormats(com.journeyapps.barcodescanner.ScanOptions.QR_CODE)
                .setPrompt("Scan the settings QR code on the other phone")
                .setBeepEnabled(false)
                .setOrientationLocked(false))
        }
    }

    /** A settings offer arrived over WiFi. */
    fun showSharedSettingsOffers() = shareUi.showWaitingOffers()

    /** Everything else about sharing settings lives on the Share tab. */
    fun showShareTab() {
        // With the tab hidden (the default), the offers open as a dialog.
        if (RadioLink.shareTabEnabled(this)) showTab(4) else shareUi.showWaitingOffers()
    }

    /** A settings host was heard on WiFi and waits for this phone's say-so. */
    fun showFoundSettingsHosts() = shareUi.showFoundHosts()

    /** After a shared change lands: labels that show settings are redrawn
     *  (the radio's and the Coverage picker's). */
    fun onSharedSettingsApplied() {
        if (::coveragePicker.isInitialized) updateCoveragePickerLabels()
    }
    // Chaquopy calls cross into the interpreter and can block on its GIL;
    // doing that on the UI thread would jank the refresh.
    private val executor = Executors.newSingleThreadExecutor()

    private lateinit var localBox: LinearLayout
    private lateinit var peerBox: LinearLayout
    private lateinit var peerHeading: TextView
    private lateinit var messageBox: LinearLayout
    private lateinit var messageHeading: TextView
    private lateinit var keyLine: TextView
    private lateinit var logLine: TextView
    private lateinit var logToggle: Button
    private lateinit var surveyLine: TextView
    private lateinit var surveyButton: Button
    private lateinit var rangeLine: TextView
    private lateinit var rangeButton: Button
    private lateinit var advancedBox: LinearLayout
    private lateinit var audioBench: LinearLayout
    private lateinit var rxMeter: RxLevelMeter
    private lateinit var overrideNote: TextView
    private val overrideButtons = mutableListOf<Triple<String, String, Button>>()
    private lateinit var statusPage: View
    private lateinit var radioTestPage: View
    private lateinit var nav: com.google.android.material.bottomnavigation.BottomNavigationView
    private lateinit var meshPage: View
    private lateinit var meshDiagram: MeshDiagramView
    private lateinit var meshListBox: LinearLayout
    private lateinit var meshNote: TextView
    private lateinit var coveragePage: View
    private lateinit var sharePage: View
    // The whole page's scroller, for jumping a search result into view.
    private lateinit var pageScroll: ScrollView
    // Search target key -> (tab it lives on, the view to scroll to).
    private val searchTargets = mutableMapOf<String, Pair<Int, View>>()
    // Built always, shown only while Expert mode is on
    // on: building it lazily would mean the first tap on a newly enabled tab
    // opened nothing.
    private lateinit var flashPage: View
    private lateinit var coverageMap: CoverageMapView
    private lateinit var coverageStatus: TextView
    private lateinit var coveragePicker: Spinner
    private lateinit var coveragePickerAdapter: ArrayAdapter<String>
    // What the radio section was last read as, for the LoRa label; refreshed
    // with every computation since the radio dialog can change it any time.
    private var coverageLoraSummary: String? = null
    // One button for the whole download: tap, drag a box, confirm. (Was
    // Select area + Download area + Saved areas; a saved area is deleted by
    // long-pressing inside it now.)
    private lateinit var coverageDownloadButton: Button
    private var coverageStatusBeforeSelect: CharSequence? = null
    private var coverageDownloading = false
    private lateinit var coveragePeerStatus: TextView
    private lateinit var coveragePeerToggle: android.widget.CompoundButton
    // Guards against stacking coverage runs: the fetch + compute is seconds
    // long, and a radio change mid-run must not queue a second one. Also set
    // for the whole of an area download, which is the longer of the two.
    private var coverageComputing = false
    // The transmitter point the operator chose by long-pressing the map, or
    // null for "this phone's GPS position".
    private var coverageTx: DoubleArray? = null
    // The bbox the street basemap was last fetched for, so a small pan does
    // not refetch.
    private var basemapBox: DoubleArray? = null
    private var basemapFetching = false
    // Coverage work gets its own threads: an area download is up to a minute
    // of network, and on the shared executor it would stall the status
    // page's refresh for all of it. The basemap is separate again so the map
    // can still be panned and oriented while a download runs.
    private val coverageExecutor = Executors.newSingleThreadExecutor()
    // FOLLOWING: while the Coverage tab is open and no point has been chosen
    // by hand (coverageTx == null), live fixes come in here, and a move of
    // more than FOLLOW_RECOMPUTE_M from the last computed point recomputes --
    // which brings the new place's streets and names with it.
    private var coverageFix: Location? = null
    private var coverageComputedAt: DoubleArray? = null
    private var followingLocation = false
    private val coverageLocationListener = object : android.location.LocationListener {
        override fun onLocationChanged(location: Location) {
            coverageFix = location
            maybeFollow()
        }
        // Declared explicitly: before API 30 these have no default bodies,
        // and a lambda listener would throw AbstractMethodError on minSdk 26.
        @Deprecated("platform callback")
        override fun onStatusChanged(provider: String?, status: Int, extras: Bundle?) {}
        override fun onProviderEnabled(provider: String) {}
        override fun onProviderDisabled(provider: String) {}
    }
    private val basemapExecutor = Executors.newSingleThreadExecutor()
    // OTHER NODES' FOOTPRINTS: every PEER_REFRESH_MS while the tab is open,
    // ask the bridge where peers last said they were and compute each one's
    // reach that is new, has moved FOLLOW_RECOMPUTE_M, or was drawn for
    // another radio. Its own thread, so a peer's area download (~35 s)
    // never holds up the operator's own map. peerStates is touched only on
    // peerExecutor.
    private val peerExecutor = Executors.newSingleThreadExecutor()
    private class PeerState(val lat: Double, val lon: Double, val radio: String,
                            val coverage: JSONArray?, val note: String?,
                            val minKm: Double, val maxKm: Double)
    private val peerStates = HashMap<String, PeerState>()
    private val peerWaitingSince = HashMap<String, Long>()   // see PeerQueue
    private var peerRefreshing = false
    private val peerRefresh = object : Runnable {
        override fun run() {
            if (currentTab != 3) return
            refreshPeers()
            handler.postDelayed(this, PEER_REFRESH_MS)
        }
    }
    // Which tab is showing, so the refresh only asks for the mesh picture
    // while somebody can see it.
    private var currentTab = 0
    // The Network tab holds two pages (2 = Mesh, 3 = Coverage) behind its own
    // sub-tab bar; this is the one it last showed.
    private var networkSub = 2
    private lateinit var networkTabs: com.google.android.material.tabs.TabLayout
    private var syncingNetworkTabs = false
    // The last picture fetched, kept so a tap or a view toggle can redraw the
    // list without waiting up to 2 s for the next poll.
    private var lastMeshView: JSONObject? = null

    private val refresh = object : Runnable {
        override fun run() {
            executor.execute {
                val json = fetchStatus()
                // Fetched separately from the main status because a survey
                // runs when the bridge is otherwise idle, and its progress has
                // to keep updating even while fetchStatus() is returning
                // nothing useful.
                val sweep = try {
                    callPython("sweep_status")?.let { JSONObject(it) }
                } catch (e: Exception) {
                    null
                }
                val range = try {
                    callPython("range_test_status")?.let { JSONObject(it) }
                } catch (e: Exception) {
                    null
                }
                // Only while the Mesh tab is open: it is a separate call so the
                // picture costs nothing the rest of the time.
                val meshView = if (currentTab == 2) fetchMeshView() else null
                handler.post {
                    render(json)
                    renderSurvey(sweep)
                    renderRangeTest(range)
                    if (meshView != null) renderMesh(meshView)
                }
            }
            handler.postDelayed(this, REFRESH_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // A genuinely new install gets the guided setup instead of a screen
        // whose empty tiles cannot explain which permission or radio step is
        // missing. An upgraded install has a stored link and is left alone.
        //
        // Debug builds can also open it explicitly, the same way FM_TEST is a
        // debug-only hook: the guide is not exported, so adb cannot start it
        // directly for a bench check.
        if (BuildConfig.DEBUG && intent.getBooleanExtra("onboarding", false)) {
            // Not manual: Finish must exercise the same path a new install
            // takes, starting MainActivity again.
            startActivity(Intent(this, OnboardingActivity::class.java))
            finish()
            return
        }
        if (savedInstanceState == null && Onboarding.shouldShow(this)) {
            startActivity(Intent(this, OnboardingActivity::class.java))
            finish()
            return
        }
        setContentView(buildUi())
        PythonRnsService.startBridge(applicationContext)
        // Android 13+ drops every notification SILENTLY until the app asks,
        // and nothing did: settings offered over WiFi while ATAK is in front
        // went unseen on both phones. Asked on a fresh start only; Android
        // itself stops showing the dialog after two refusals.
        if (savedInstanceState == null && Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) !=
                PackageManager.PERMISSION_GRANTED
        ) {
            ActivityCompat.requestPermissions(
                this, arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQ_NOTIFICATIONS)
        }
        // Auto-started rather than left to the manual toggle: a field test
        // needs the log running from the moment the app comes up, including
        // the fresh process a bridge restart launches -- see restartApp()'s
        // own comment on why that has to kill and relaunch. start() already
        // no-ops if a recording is already in progress, so this is safe on
        // every onCreate() re-entry.
        LogRecorder.start(applicationContext)
        Log.i(TAG, "log recording resumed: ${LogRecorder.currentLogFile()?.name}")
        renderLog()
        if (savedInstanceState == null) openFromGuide(intent.getStringExtra(EXTRA_OPEN))
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        openFromGuide(intent.getStringExtra(EXTRA_OPEN))
    }

    /**
     * The setup guide's last page offers direct buttons instead of leaving the
     * operator to find the Status tab. A short delay lets the bridge's first
     * read of the radio config answer, so Network settings is not shown as
     * unavailable for the second it takes Python to start.
     */
    private fun openFromGuide(open: String?) {
        if (open.isNullOrEmpty()) return
        handler.postDelayed({
            when (open) {
                "network" -> showNetworkSettings()
                "scan" -> shareUi.scanQr()
                "share" -> showShareTab()
            }
        }, 700)
    }

    override fun onCreateOptionsMenu(menu: Menu): Boolean {
        menu.add(Menu.NONE, MENU_SEARCH, Menu.NONE, "Search settings")
            .setIcon(R.drawable.ic_search)
            .setShowAsAction(MenuItem.SHOW_AS_ACTION_ALWAYS)
        return true
    }

    override fun onOptionsItemSelected(item: MenuItem): Boolean {
        if (item.itemId == MENU_SEARCH) {
            showSettingsSearch()
            return true
        }
        return super.onOptionsItemSelected(item)
    }

    private fun showSettingsSearch() {
        SettingsSearchDialog(this) { hit -> openSearchHit(hit) }.show()
    }

    /**
     * A search result names a setting; this opens the same screen its normal
     * button would. For a control that lives on a page rather than in a
     * dialog, the target map built with that page says which tab and view.
     */
    private fun openSearchHit(hit: SettingsSearch.Hit) {
        when (hit.action) {
            SettingsSearch.ACTION_NETWORK -> showNetworkSettings()
            SettingsSearch.ACTION_RADIO_LINK -> showRadioLinkDialog()
            SettingsSearch.ACTION_COVERAGE_MODEL -> showCoverageSettings()
            SettingsSearch.ACTION_SHARE_QR -> shareUi.showQrShare()
            SettingsSearch.ACTION_SCAN_QR -> shareUi.scanQr()
            SettingsSearch.ACTION_PIN -> shareUi.showPinAndTrusted()
            SettingsSearch.ACTION_SERVERS -> shareUi.showServersAndHosts()
            SettingsSearch.ACTION_HOST -> shareUi.showHostSettings()
            SettingsSearch.ACTION_PUSH -> shareUi.showPushSettings()
            SettingsSearch.ACTION_SETUP_GUIDE -> startActivity(
                Intent(this, OnboardingActivity::class.java)
                    .putExtra(OnboardingActivity.EXTRA_MANUAL, true)
            )
            SettingsSearch.ACTION_SHARE_TAB -> {
                // The Share tab is optional. If it is hidden, show the switch
                // that adds it rather than a page the bottom bar cannot select.
                if (RadioLink.shareTabEnabled(this)) showTab(4)
                else goToSearchTarget("adv_advanced_features")
            }
            SettingsSearch.ACTION_TAB ->
                hit.target.toIntOrNull()?.let { showTab(it) }
            SettingsSearch.ACTION_GOTO -> goToSearchTarget(hit.target)
        }
    }

    /**
     * Jump to a view on a page. Some advanced settings are inside a box that
     * is hidden until "Expert mode" is on; there is no view to
     * scroll to then, so send the operator to that switch instead.
     */
    private fun goToSearchTarget(key: String) {
        val advancedOnly = setOf(
            "adv_status_details", "adv_link", "adv_log", "adv_diagnostics", "adv_bridge"
        )
        if (key in advancedOnly && !RadioLink.advancedEnabled(this)) {
            showTab(1)
            searchTargets["adv_advanced_features"]?.let {
                pageScroll.post { scrollToSetting(it.second) }
            }
            Toast.makeText(this, "Turn on Show advanced features to reach this setting",
                Toast.LENGTH_LONG).show()
            return
        }
        val target = searchTargets[key] ?: return
        showTab(target.first)
        pageScroll.post { scrollToSetting(target.second) }
    }

    /** Scroll the page to [view] and briefly mark it, so the eye can find it. */
    private fun scrollToSetting(view: View) {
        if (!::pageScroll.isInitialized || view.parent == null) return
        var y = 0
        var v: View? = view
        while (v != null && v !== pageScroll) {
            y += v.top
            val parent = v.parent
            v = if (parent is View) parent else null
        }
        pageScroll.smoothScrollTo(0, (y - dp(20)).coerceAtLeast(0))
        val was = view.foreground
        view.foreground = ColorDrawable(Color.argb(56, 51, 64, 51))
        handler.postDelayed({ view.foreground = was }, 1800)
    }

    /** Register a page control for search without keeping a second copy of it. */
    private fun rememberSearchTarget(key: String, tab: Int, view: View): View {
        searchTargets[key] = tab to view
        return view
    }

    override fun onResume() {
        super.onResume()
        // Only poll while visible. The bridge itself is unaffected either way.
        handler.post(refresh)
        if (currentTab == 3) {
            startFollowingLocation()
            handler.removeCallbacks(peerRefresh)
            handler.post(peerRefresh)
        }
        registerCoverageFixHook()
        if (currentTab == 4) shareUi.pageVisible(true)
        visible = this
        pendingOpen?.let {
            pendingOpen = null
            openFromGuide(it)
        }
        // Opened from the "settings are waiting" notification, or came back
        // after one arrived: show it.
        if (SettingsShareUi.unseenOffer) showSharedSettingsOffers()
        else if (SettingsShareUi.unseenHost) showFoundSettingsHosts()
        checkRadioPairing()
    }

    override fun onPause() {
        super.onPause()
        if (visible === this) visible = null
        shareUi.pageVisible(false)
        handler.removeCallbacks(refresh)
        stopFollowingLocation()
        handler.removeCallbacks(peerRefresh)
        coverageFixHook?.let { unregisterReceiver(it) }
        coverageFixHook = null
    }

    override fun onDestroy() {
        super.onDestroy()
        flashUi.destroy()
        executor.shutdownNow()
        coverageExecutor.shutdownNow()
        basemapExecutor.shutdownNow()
        peerExecutor.shutdownNow()
    }

    private fun buildUi(): View {
        val statusRoot = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(20), dp(20), dp(20))
        }

        // The old "ATAK ↔ Reticulum bridge" heading lived here and said exactly
        // what the title bar directly above it already says, at the top of the
        // screen -- the most valuable space there is. The node's own identity
        // goes here instead, which is the thing you actually check first.
        localBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        statusRoot.addView(localBox)

        // The live receive-level bar. Built once, outside localBox, which the
        // 2 s refresh tears down: the meter redraws itself every frame from
        // the receive loop's own numbers (see RxLevelMeter).
        rxMeter = RxLevelMeter(this).apply {
            visibility = if (RadioLink.fmInUse(this@MainActivity)) View.VISIBLE else View.GONE
        }
        statusRoot.addView(rxMeter)

        statusRoot.addView(buildKeySection())

        statusRoot.addView(buildSettingsControls())

        // Above the node list, and hidden entirely when there is nothing to
        // say. An undelivered message is the only thing on this screen the
        // user may actually need to act on, so it must not be something you
        // have to scroll a long peer list to find.
        messageHeading = TextView(this).apply {
            text = "Messages"
            Ui.heading(this)
            setPadding(0, dp(20), 0, dp(6))
            visibility = View.GONE
        }
        statusRoot.addView(messageHeading)

        messageBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            visibility = View.GONE
        }
        statusRoot.addView(messageBox)

        peerHeading = TextView(this).apply {
            text = "Nodes"
            Ui.heading(this)
            setPadding(0, dp(20), 0, dp(6))
        }
        statusRoot.addView(peerHeading)

        peerBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        statusRoot.addView(peerBox)
        statusPage = statusRoot

        radioTestPage = buildRadioTestControls().apply {
            visibility = View.GONE
        }
        meshPage = buildMeshPage().apply { visibility = View.GONE }
        coveragePage = buildCoveragePage().apply { visibility = View.GONE }
        sharePage = shareUi.buildPage().apply { visibility = View.GONE }
        flashPage = flashUi.buildPage().apply { visibility = View.GONE }

        // Mesh and Coverage share the Network tab, each as a sub-tab.
        networkTabs = com.google.android.material.tabs.TabLayout(this).apply {
            addTab(newTab().setText("People"))
            addTab(newTab().setText("Map"))
            visibility = View.GONE
            addOnTabSelectedListener(object :
                com.google.android.material.tabs.TabLayout.OnTabSelectedListener {
                override fun onTabSelected(tab: com.google.android.material.tabs.TabLayout.Tab) {
                    if (!syncingNetworkTabs) showTab(2 + tab.position)
                }
                override fun onTabUnselected(tab: com.google.android.material.tabs.TabLayout.Tab) {}
                override fun onTabReselected(tab: com.google.android.material.tabs.TabLayout.Tab) {}
            })
        }

        val pages = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(statusPage)
            addView(radioTestPage)
            addView(networkTabs)
            addView(meshPage)
            addView(coveragePage)
            addView(sharePage)
            addView(flashPage)
        }

        // The WHOLE page scrolls, not just the node list. Scrolling only the
        // node list was survivable while the controls sat above it, but in
        // landscape -- or on any short screen -- everything below the status
        // block is simply unreachable, buttons included. Found by trying to
        // press Survey on a phone lying on its side.
        //
        // Replaces the inner ScrollView rather than nesting inside it: two
        // scrolling containers on one axis fight each other for the gesture.
        pageScroll = ScrollView(this).apply { addView(pages) }

        // Material 3's navigation bar, at the bottom, for the five top-level
        // destinations (Google's guidelines, 2026-10-22: a bar for 3-5
        // destinations, icon AND label, within reach of a thumb). Outside the
        // ScrollView so it never scrolls away.
        pageScroll.layoutParams =
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        return LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(pageScroll)
            addView(buildNavBar())
        }
    }

    private fun buildNavBar(): View {
        nav = com.google.android.material.bottomnavigation.BottomNavigationView(this).apply {
            // Labels on every item, not only the selected one: five short
            // words, and an operator in the field should not have to learn
            // the icons.
            labelVisibilityMode =
                com.google.android.material.navigation.NavigationBarView.LABEL_VISIBILITY_LABELED
            // Item ids are page indices; Network (id 2) opens whichever of
            // Mesh (2) or Coverage (3) it showed last.
            // More last, far right (operator, 2026-12-12): Tracker and More
            // swapped, so More is the corner tab. Share and Tracker, when
            // shown, sit before it.
            listOf(Triple(0, "Home", R.drawable.ic_nav_status),
                   Triple(2, "Team", R.drawable.ic_nav_mesh),
                   Triple(4, "Share", R.drawable.ic_nav_share),
                   Triple(5, "Tracker", R.drawable.ic_nav_flash),
                   Triple(1, "More", R.drawable.ic_nav_debug)).forEachIndexed { order, (id, label, icon) ->
                menu.add(android.view.Menu.NONE, id, order, label).setIcon(icon)
            }
            menu.findItem(4).isVisible = RadioLink.shareTabEnabled(this@MainActivity)
            // Tracker setup (name and key) lives behind Expert mode: it
            // writes to whatever board is plugged in.
            menu.findItem(5).isVisible =
                RadioLink.advancedEnabled(this@MainActivity) &&
                    TrackerSetupUi.enabled(this@MainActivity)
            setOnItemSelectedListener { item ->
                val target = if (item.itemId == 2) networkSub else item.itemId
                if (target != currentTab) showTab(target)
                true
            }
        }
        showTab(0)
        return nav
    }

    private fun showTab(index: Int) {
        currentTab = index
        statusPage.visibility = if (index == 0) View.VISIBLE else View.GONE
        radioTestPage.visibility = if (index == 1) View.VISIBLE else View.GONE
        meshPage.visibility = if (index == 2) View.VISIBLE else View.GONE
        coveragePage.visibility = if (index == 3) View.VISIBLE else View.GONE
        sharePage.visibility = if (index == 4) View.VISIBLE else View.GONE
        flashPage.visibility = if (index == 5) View.VISIBLE else View.GONE
        val network = index == 2 || index == 3
        networkTabs.visibility = if (network) View.VISIBLE else View.GONE
        if (network) {
            networkSub = index
            if (networkTabs.selectedTabPosition != index - 2) {
                syncingNetworkTabs = true
                networkTabs.getTabAt(index - 2)?.select()
                syncingNetworkTabs = false
            }
        }
        // Opened from code (showShareTab): the bar follows.
        val navId = if (network) 2 else index
        if (::nav.isInitialized && nav.selectedItemId != navId) nav.selectedItemId = navId
        shareUi.pageVisible(index == 4)
        flashUi.pageVisible(index == 5)
        // Straight away rather than on the next 2 s tick, so the tab does not
        // open blank. A no-op before onCreate finishes -- the first resume
        // posts the refresh anyway.
        if (index == 2) executor.execute {
            val view = fetchMeshView()
            handler.post { if (view != null) renderMesh(view) }
        }
        handler.removeCallbacks(peerRefresh)
        if (index == 3) {
            refreshCoverage()
            startFollowingLocation()
            handler.post(peerRefresh)
        } else {
            stopFollowingLocation()
        }
    }

    /**
     * Mesh tab: a picture of who this phone hears, on which radio, and how
     * well, with the exact numbers listed underneath.
     *
     * Everything shown is decided in mesh_view.py; this only lays it out. The
     * probable-line switch is a per-phone convenience, so plain SharedPreferences,
     * separate from RadioLink's.
     */
    private fun buildMeshPage(): View {
        val prefs = getSharedPreferences("mesh_tab", Context.MODE_PRIVATE)
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(10), dp(20), dp(20))
        }

        meshDiagram = MeshDiagramView(this).apply {
            showProbable = prefs.getBoolean("probable", true)
            onSelect = { lastMeshView?.let { renderMeshList(it) } }
        }

        box.addView(com.google.android.material.materialswitch.MaterialSwitch(this).apply {
            text = "Show probable links between other nodes"
            textSize = 13f
            isChecked = meshDiagram.showProbable
            setOnCheckedChangeListener { _, checked ->
                meshDiagram.showProbable = checked
                prefs.edit().putBoolean("probable", checked).apply()
            }
        })

        box.addView(com.google.android.material.materialswitch.MaterialSwitch(this).apply {
            text = "Show routing paths through relays"
            textSize = 13f
            isChecked = prefs.getBoolean("routing_paths", true)
            setOnCheckedChangeListener { _, checked ->
                meshDiagram.showRoutingPaths = checked
                prefs.edit().putBoolean("routing_paths", checked).apply()
            }
        })

        meshNote = TextView(this).apply {
            textSize = 12f
            setTextColor(COLOR_IDLE)
            setPadding(0, dp(4), 0, dp(8))
            text = "Loading…"
        }
        box.addView(meshNote)
        box.addView(meshDiagram)

        box.addView(TextView(this).apply {
            text = "Links"
            Ui.heading(this)
            setPadding(0, dp(16), 0, dp(6))
        })
        meshListBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        box.addView(meshListBox)
        return box
    }

    /**
     * Coverage tab: how far the chosen radio reaches from a transmitter
     * point, drawn over the real streets and buildings.
     *
     * The point is this phone's GPS fix, or anywhere the operator long-
     * presses on the map. "Select area" lets them drag a box; "Download
     * area" then pulls Overture's buildings (real heights) and streets for it
     * ON THE PHONE (coverage.download_area -> overture_tiles) and keeps them
     * offline, so every later computation inside the box uses them.
     *
     * The heavy lifting is all coverage.py's; this lays out the controls and
     * hands results to CoverageMapView. Work runs on coverageExecutor.
     */
    private fun buildCoveragePage(): View {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(10), dp(20), dp(20))
        }

        // Keys must match RADIOS in coverage.py; the label is shown, the key
        // is what compute() receives (selectedCoverageRadio). The labels say
        // which settings each will be drawn with -- LoRa's from the radio
        // section, FM's from this tab's own settings -- and change with them.
        coveragePickerAdapter = ArrayAdapter(
            this@MainActivity, android.R.layout.simple_spinner_dropdown_item,
            ArrayList(coveragePickerLabels())
        )
        coveragePicker = Spinner(this).apply {
            adapter = coveragePickerAdapter
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            // The last radio picked, kept across reboots. Set BEFORE the
            // listener, which also fires once during layout.
            setSelection(CoverageSettings.radioIndex(this@MainActivity)
                .coerceIn(0, coveragePickerAdapter.count - 1))
            onItemSelectedListener = object : android.widget.AdapterView.OnItemSelectedListener {
                override fun onItemSelected(parent: android.widget.AdapterView<*>?, view: View?,
                                            position: Int, id: Long) {
                    // Spinner also fires this once during layout, with the
                    // position it was given: only a real change recomputes.
                    if (position == CoverageSettings.radioIndex(this@MainActivity)) return
                    CoverageSettings.setRadioIndex(this@MainActivity, position)
                    refreshCoverage()
                    refreshPeers()
                }
                override fun onNothingSelected(parent: android.widget.AdapterView<*>?) {}
            }
        }
        val pickerRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        pickerRow.addView(coveragePicker)
        pickerRow.addView(Ui.textButton(this, "Model…").apply {
            setOnClickListener { showCoverageSettings() }
        })
        box.addView(rememberSearchTarget("coverage_radio", 3, pickerRow))

        // Less side padding than a lone button, so a label stays whole
        // instead of breaking mid-word.
        fun smallButton(label: String, onClick: () -> Unit) = Ui.outlined(this, label).apply {
            setPadding(dp(8), paddingTop, dp(8), paddingBottom)
            maxLines = 2
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                .apply { marginStart = dp(2); marginEnd = dp(2) }
            setOnClickListener { onClick() }
        }

        // No Recompute button (removed 2026-11-10): coverage recomputes by
        // itself on opening the tab, a radio pick, a Model save, a long-press,
        // a finished download and 100 m of movement; My location is the retry
        // after a failed run. A pick made while a run is going is queued, not
        // raced -- see coverageRecomputeWanted.
        val row1 = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        row1.addView(rememberSearchTarget("coverage_location", 3, smallButton("My location") {
            coverageTx = null
            // Start again from the system's own fix: a held live fix may be a
            // debug test fix, or simply stale.
            coverageFix = null
            refreshCoverage()
        }))
        // Hybrid (satellite + street names) is the default view; the choice
        // is kept across reboots.
        val satelliteButton = smallButton(
            if (CoverageSettings.satellite(this)) "Streets view" else "Satellite view") {}
        satelliteButton.setOnClickListener {
            coverageMap.satellite = !coverageMap.satellite
            CoverageSettings.setSatellite(this@MainActivity, coverageMap.satellite)
            satelliteButton.text =
                if (coverageMap.satellite) "Streets view" else "Satellite view"
        }
        row1.addView(rememberSearchTarget("coverage_satellite", 3, satelliteButton))
        box.addView(row1)

        val row2 = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        coverageDownloadButton = smallButton("Download an area for offline use") { onDownloadButton() }
        row2.addView(rememberSearchTarget("coverage_download", 3, coverageDownloadButton))
        box.addView(row2)

        coverageStatus = TextView(this).apply {
            textSize = 12f
            setTextColor(COLOR_IDLE)
            setPadding(0, dp(4), 0, dp(8))
            text = "Open to compute coverage at this phone's location. " +
                "Long-press the map to compute somewhere else."
        }
        box.addView(coverageStatus)

        coveragePeerToggle = com.google.android.material.materialswitch.MaterialSwitch(this).apply {
            text = "Show other nodes' coverage"
            textSize = 12f
            isChecked = CoverageSettings.showPeers(this@MainActivity)
            setOnCheckedChangeListener { _, on ->
                CoverageSettings.setShowPeers(this@MainActivity, on)
                coverageMap.showPeers = on
                coveragePeerStatus.visibility = if (on) View.VISIBLE else View.GONE
                if (on) refreshPeers()
            }
        }
        box.addView(rememberSearchTarget("coverage_peers", 3, coveragePeerToggle))
        coveragePeerStatus = TextView(this).apply {
            textSize = 12f
            setTextColor(COLOR_IDLE)
            setPadding(0, 0, 0, dp(8))
            text = "No other nodes have reported a position yet."
        }
        box.addView(coveragePeerStatus)

        coverageMap = CoverageMapView(this).apply {
            onLongPress = { lat, lon -> onCoverageLongPress(lat, lon) }
            onSelection = { sel -> onCoverageSelection(sel) }
            onViewportSettled = { s, w, n, e -> maybeFetchBasemap(s, w, n, e) }
            satellite = CoverageSettings.satellite(this@MainActivity)
            showPeers = coveragePeerToggle.isChecked
        }
        if (!coveragePeerToggle.isChecked) coveragePeerStatus.visibility = View.GONE
        box.addView(coverageMap)
        refreshSavedAreas()
        return box
    }

    private fun coveragePickerLabels(): List<String> = listOf(
        "LoRa — " + (coverageLoraSummary ?: "the Radio settings"),
        "FM ${CoverageSettings.fmMhz(this)} MHz, ${CoverageSettings.fmW(this)} W",
    )

    private fun updateCoveragePickerLabels() {
        val pos = coveragePicker.selectedItemPosition
        coveragePickerAdapter.clear()
        coveragePickerAdapter.addAll(coveragePickerLabels())
        coveragePickerAdapter.notifyDataSetChanged()
        coveragePicker.setSelection(pos)
    }

    /**
     * Everything coverage.compute() is to model with, as its params JSON:
     * LoRa from the radio in use (rns_bridge.coverage_radio: what an RNode
     * reports, what a Meshtastic board is set to, else the app's Radio
     * settings), FM and the transmitter height from CoverageSettings. CALLS PYTHON -- background threads only. Without the
     * transmitter height when [forPeer], since that height is this phone's
     * antenna, not theirs (compute_peer ignores it anyway; leaving it out
     * keeps a height change from looking like a radio change to the peer
     * loop).
     */
    private fun coverageParams(forPeer: Boolean = false): JSONObject {
        val p = CoverageSettings.params(this)
        if (forPeer) p.remove(CoverageSettings.KEY_TX_HEIGHT_M)
        try {
            val r = JSONObject(callPython("coverage_radio") ?: "{}")
            if (r.has("preset")) {
                p.put("lora_preset", r.optString("preset"))
                p.put("lora_freq_mhz", r.optString("frequency_mhz"))
                p.put("lora_tx_dbm", r.optInt("txpower_dbm"))
                p.put("lora_source", r.optString("source"))
                val summary = "${r.optString("preset")}, ${r.optString("frequency_mhz")} MHz, " +
                    "${r.optInt("txpower_dbm")} dBm (${r.optString("source")})"
                handler.post {
                    if (summary != coverageLoraSummary) {
                        coverageLoraSummary = summary
                        updateCoveragePickerLabels()
                    }
                }
            }
        } catch (e: Exception) {
            // No bridge yet: compute() falls back to RADIOS' LoRa, and the
            // result's label says which numbers were used.
        }
        return p
    }

    /** The FM frequency and power and the transmitter height, saved across
     *  reboots. */
    private fun showCoverageSettings() {
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(12), dp(24), 0)
        }
        fun field(label: String, value: String): EditText {
            layout.addView(TextView(this).apply {
                text = label
                textSize = 12f
                setTextColor(COLOR_HEADING)
                setPadding(0, dp(10), 0, 0)
            })
            return EditText(this).apply {
                inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
                setSingleLine()
                setText(value)
                layout.addView(this)
            }
        }
        val fm = field("FM frequency (MHz) — VHF or UHF", CoverageSettings.fmMhz(this))
        val fmW = field("FM transmit power (W)", CoverageSettings.fmW(this))
        // One height for both radios, and said so on the field: it sits
        // below the FM fields, and an operator changing it for FM would
        // otherwise not expect the LoRa map to move too.
        val height = field("Transmitter antenna height above ground (m) — " +
                           "applies to LoRa AND FM coverage",
                           CoverageSettings.txHeightM(this))
        layout.addView(TextView(this).apply {
            text = "The antenna height above is used for this phone's coverage on both " +
                "LoRa and FM. The receiver is always modelled as a handheld at 1.5 m, and other " +
                "nodes' coverage keeps 1.5 m for their transmitter too. LoRa uses the " +
                "radio in use: " + (coverageLoraSummary ?: "its preset, frequency and power") +
                " — change those under Network settings."
            textSize = 12f
            setTextColor(COLOR_IDLE)
            setPadding(0, dp(12), 0, 0)
        })
        // Scrollable: the fields and the note do not fit above the keyboard,
        // and without this Save sat hidden behind it (seen on the OnePlus).
        val scroller = android.widget.ScrollView(this).apply { addView(layout) }
        val dialog = MaterialAlertDialogBuilder(this)
            .setTitle("Coverage model")
            .setView(scroller)
            .setPositiveButton("Save", null)
            .setNeutralButton("Defaults", null)
            .setNegativeButton("Cancel", null)
            .create()
        // ...and the window must shrink to the space above the keyboard for
        // the scrolling to reach Save; a dialog does not by default.
        @Suppress("DEPRECATION")
        dialog.window?.setSoftInputMode(
            android.view.WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE)
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener {
                fm.setText(CoverageSettings.DEFAULT_FM_MHZ)
                fmW.setText(CoverageSettings.DEFAULT_FM_W)
                height.setText(CoverageSettings.DEFAULT_TX_HEIGHT_M)
            }
            // Kept open on a bad value: Python says what is wrong, and the
            // operator fixes it without retyping the other two.
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val f = fm.text.toString().trim()
                val fw = fmW.text.toString().trim()
                val h = height.text.toString().trim()
                coverageExecutor.execute {
                    val problem = PythonRnsService.callModule("coverage", "check_settings",
                        CoverageSettings.params(this, f, fw, h).toString())
                    handler.post {
                        when {
                            problem == null -> Toast.makeText(this,
                                "Cannot check the settings — the Python bridge is not up yet.",
                                Toast.LENGTH_LONG).show()
                            problem.isNotEmpty() -> Toast.makeText(this, problem, Toast.LENGTH_LONG).show()
                            !CoverageSettings.save(this, f, fw, h) -> Toast.makeText(this,
                                "Could not save the settings.", Toast.LENGTH_LONG).show()
                            else -> {
                                dialog.dismiss()
                                updateCoveragePickerLabels()
                                Toast.makeText(this, "Coverage model saved", Toast.LENGTH_SHORT).show()
                                refreshCoverage()
                                refreshPeers()
                            }
                        }
                    }
                }
            }
        }
        dialog.show()
    }

    /** Radio key for the picker's current position, safe across reorderings
     *  by staying keyed to the label list rather than a hardcoded index. */
    private fun selectedCoverageRadio(): String = when (coveragePicker.selectedItemPosition) {
        0 -> "lora"
        else -> "fm"
    }

    /** A recompute was asked for while a run held the executor (a radio
     *  picked mid-run, say): done when that run ends, with the settings as
     *  they are THEN, instead of being dropped. */
    private var coverageRecomputeWanted = false

    /** Called where a run ends: the queued recompute if one was asked for,
     *  else whether the phone has moved on. */
    private fun afterCoverageRun() {
        if (coverageRecomputeWanted) {
            coverageRecomputeWanted = false
            refreshCoverage()
        } else {
            maybeFollow()
        }
    }

    private fun refreshCoverage() {
        if (coverageComputing) {
            coverageRecomputeWanted = true
            return
        }
        val tx = coverageTx
        val lat: Double
        val lon: Double
        if (tx != null) {
            lat = tx[0]
            lon = tx[1]
        } else {
            if (!hasLocationPermission()) {
                ActivityCompat.requestPermissions(
                    this,
                    arrayOf(
                        Manifest.permission.ACCESS_FINE_LOCATION,
                        Manifest.permission.ACCESS_COARSE_LOCATION
                    ),
                    REQ_LOCATION
                )
                coverageStatus.text = "Location permission is needed to compute coverage here."
                return
            }
            // The listener's fix when it is the newer one: lastKnownLocation can
            // lag a moving phone by however long since another app asked.
            val known = lastLocation()
            val live = coverageFix
            val location = if (live != null && (known == null || live.time >= known.time)) live else known
            if (location == null) {
                coverageStatus.text = "No location yet — enable location, or long-press " +
                    "the map to choose a point."
                return
            }
            lat = location.latitude
            lon = location.longitude
        }
        val radio = selectedCoverageRadio()
        if (tx == null) coverageComputedAt = doubleArrayOf(lat, lon)
        coverageComputing = true
        // This run reads the picker and settings as they are now, so it is
        // the recompute anybody queued.
        coverageRecomputeWanted = false
        coverageStatus.text = "Computing… (a new place downloads Overture buildings and " +
            "terrain first, then is kept offline)"
        val poll = startCoverageProgressPoll()
        coverageExecutor.execute {
            val json = PythonRnsService.callModule(
                "coverage", "compute", lat.toString(), lon.toString(), radio,
                coverageParams().toString()
            )
            handler.post {
                coverageComputing = false
                handler.removeCallbacks(poll)
                showCoverageResult(json, recenter = tx == null)
                // A compute in a new place saves an automatic area; outline it.
                refreshSavedAreas()
                // A radio picked while this ran, or the phone moved on.
                afterCoverageRun()
            }
        }
    }

    private fun showCoverageResult(json: String?, recenter: Boolean) {
        val obj = try {
            if (json != null) JSONObject(json) else null
        } catch (e: Exception) {
            null
        }
        when {
            obj == null -> coverageStatus.text =
                "Coverage unavailable — the Python bridge is not up yet."
            obj.has("error") -> coverageStatus.text =
                "Coverage failed: ${obj.optString("error")}"
            else -> {
                coverageMap.setModel(obj, recenter)
                val s = obj.optJSONObject("stats")
                val where = if (coverageTx == null) "from this phone (follows it as it moves)"
                            else "from the chosen point"
                val h = obj.optDouble("tx_height_m", 1.5)
                val heightNote = if (h != 1.5) String.format(Locale.US, ", antenna at %.1f m", h) else ""
                var text = String.format(
                    Locale.US, "%s%s %s — reaches %.2f–%.2f km. Buildings: %s.",
                    obj.optString("label"), heightNote, where,
                    s?.optDouble("min_km") ?: 0.0,
                    s?.optDouble("max_km") ?: 0.0,
                    obj.optString("data_source", "?")
                )
                // A downloaded area that holds the point but not the whole
                // 2 km around it leaves the far side looking like open
                // ground; say so rather than let the green shape lie quietly.
                if (!obj.optBoolean("data_complete", true)) {
                    text += " Point is near the edge of a downloaded area — range " +
                        "toward the edge is overstated."
                }
                coverageStatus.text = text
            }
        }
    }

    /** One pass of the peer loop: positions from the bridge, then each
     *  peer's footprint, drawn as each one lands so the first does not wait
     *  for the last. */
    private fun refreshPeers() {
        if (peerRefreshing || !coverageMap.showPeers) return
        peerRefreshing = true
        val radioKey = selectedCoverageRadio()
        val radioLabel = coveragePicker.selectedItem?.toString() ?: radioKey
        peerExecutor.execute {
            val params = coverageParams(forPeer = true).toString()
            // What a footprint was drawn WITH: a changed FM frequency or radio
            // section is a recompute, the same as picking another radio.
            val radio = "$radioKey $params"
            val list = try {
                PythonRnsService.call("peer_positions")?.let { JSONArray(it) }
            } catch (e: Exception) {
                null            // the bridge's {"error": ...} is not an array
            }
            if (list == null) {
                handler.post {
                    peerRefreshing = false
                    coveragePeerStatus.text = "Other nodes: unavailable — the bridge is not up yet."
                }
                return@execute
            }
            val ids = (0 until list.length()).map { list.getJSONObject(it).optString("node_id") }
            Log.d(TAG, "peer pass: ${ids.joinToString()}")
            peerStates.keys.retainAll(ids.toSet())
            fun footprints() = (0 until list.length()).mapNotNull { i ->
                val p = list.getJSONObject(i)
                val st = peerStates[p.optString("node_id")] ?: return@mapNotNull null
                CoverageMapView.PeerFootprint(
                    p.optString("node_id"), p.optString("name"),
                    p.optDouble("lat"), p.optDouble("lon"), p.optDouble("age_s"),
                    st.coverage, st.note, st.lat, st.lon)
            }
            val byId = (0 until list.length()).associate { i ->
                list.getJSONObject(i).let { it.optString("node_id") to it }
            }
            val needs = byId.filter { (id, p) ->
                val prev = peerStates[id]
                val moved = prev != null && FloatArray(1).also {
                    Location.distanceBetween(prev.lat, prev.lon, p.optDouble("lat"), p.optDouble("lon"), it)
                }[0] >= FOLLOW_RECOMPUTE_M
                prev == null || prev.coverage == null || prev.radio != radio || moved
            }.keys
            for (id in PeerQueue.order(ids, needs, peerWaitingSince,
                                       android.os.SystemClock.elapsedRealtime())) {
                val p = byId.getValue(id)
                val lat = p.optDouble("lat")
                val lon = p.optDouble("lon")
                val t0 = android.os.SystemClock.elapsedRealtime()
                val json = PythonRnsService.callModule(
                    "coverage", "compute_peer", lat.toString(), lon.toString(), radioKey, params)
                val obj = try { json?.let { JSONObject(it) } } catch (e: Exception) { null }
                // One line per footprint, so how long a peer takes -- a saved
                // area's sweep against a download -- is measurable on a phone.
                Log.i(TAG, "peer footprint $id in ${android.os.SystemClock.elapsedRealtime() - t0} ms: " +
                    (obj?.optString("error")?.takeIf { it.isNotEmpty() } ?: obj?.optString("data_source") ?: "no answer") +
                    (obj?.optJSONObject("timing")?.let { " $it" } ?: ""))
                peerStates[id] = when {
                    obj == null -> PeerState(lat, lon, radio, null, "coverage unavailable", 0.0, 0.0)
                    obj.optBoolean("pending") -> PeerState(lat, lon, radio, null,
                        "waiting to download map data", 0.0, 0.0)
                    obj.has("error") -> PeerState(lat, lon, radio, null,
                        "no coverage: ${obj.optString("error")}", 0.0, 0.0)
                    else -> {
                        val s = obj.optJSONObject("stats")
                        PeerState(lat, lon, radio, obj.optJSONArray("coverage"),
                            if (obj.optBoolean("data_complete", true)) null else "near the edge of its map data",
                            s?.optDouble("min_km") ?: 0.0, s?.optDouble("max_km") ?: 0.0)
                    }
                }
                val shown = footprints()
                handler.post { coverageMap.setPeers(shown) }
            }
            val shown = footprints()
            // Nodes heard on the mesh that have sent no position: on the
            // mesh but not drawable, which the map alone cannot tell apart
            // from a node that is not there.
            val waiting = try {
                PythonRnsService.call("peers_awaiting_position")?.let { JSONArray(it) }
            } catch (e: Exception) {
                null
            }?.let { a -> (0 until a.length()).map { a.getJSONObject(it).optString("name") } }
                ?: emptyList()
            val waitingText = if (waiting.isEmpty()) "" else
                " Waiting for a position from ${waiting.joinToString(", ")} — heard on " +
                    "the mesh but no location sent yet (its ATAK may not have a GPS fix)."
            val text = if (list.length() == 0) {
                if (waiting.isEmpty()) "No other nodes have reported a position in the last 15 min."
                else waitingText.trim()
            } else {
                val parts = (0 until list.length()).mapNotNull { i ->
                    val p = list.getJSONObject(i)
                    val st = peerStates[p.optString("node_id")] ?: return@mapNotNull null
                    val name = p.optString("name")
                    if (st.coverage != null) String.format(Locale.US, "%s %.2f–%.2f km", name, st.minKm, st.maxKm)
                    else "$name: ${st.note}"
                }
                "Other nodes, drawn for $radioLabel from where each last reported: " +
                    parts.joinToString("; ") + "." + waitingText
            }
            handler.post {
                peerRefreshing = false
                coverageMap.setPeers(shown)
                coveragePeerStatus.text = text
            }
        }
    }

    /** One button, three jobs: start drawing a box, cancel the drawing, or
     *  stop a download that is running. */
    private fun onDownloadButton() {
        if (coverageDownloading) {
            coverageDownloadButton.isEnabled = false
            coverageDownloadButton.text = "Stopping…"
            // Not coverageExecutor: that thread is the one busy downloading.
            executor.execute { PythonRnsService.callModule("coverage", "stop_download") }
        } else {
            toggleSelectMode()
        }
    }

    private fun toggleSelectMode() {
        val on = !coverageMap.selectMode
        coverageMap.selectMode = on
        coverageDownloadButton.text = if (on) "Cancel download" else "Download an area for offline use"
        if (on) {
            coverageStatusBeforeSelect = coverageStatus.text
            coverageStatus.text = "Drag a box on the map around the area you want to keep " +
                "offline. Pinch still zooms."
        } else {
            coverageMap.clearSelection()
            // Cancelled: put back what the line said before, rather than
            // leaving the drag instruction up. A finished download overwrites
            // it straight after with its own result.
            coverageStatusBeforeSelect?.let { coverageStatus.text = it }
            coverageStatusBeforeSelect = null
        }
    }

    /** The box is drawn: ask Python how many tiles it needs, refuse it if
     *  it is too big (before any data is spent), else ask to download. */
    private fun onCoverageSelection(sel: DoubleArray?) {
        if (sel == null) return
        coverageExecutor.execute {
            val json = PythonRnsService.callModule(
                "coverage", "area_tile_count",
                sel[0].toString(), sel[1].toString(), sel[2].toString(), sel[3].toString()
            )
            handler.post {
                val obj = try { json?.let { JSONObject(it) } } catch (e: Exception) { null }
                if (obj == null || obj.has("error")) {
                    coverageStatus.text = "Cannot size that area: ${obj?.optString("error") ?: "bridge not up"}"
                    return@post
                }
                val tiles = obj.optInt("tiles")
                val limit = obj.optInt("limit")
                val hKm = (sel[2] - sel[0]) * 110.54
                val wKm = (sel[3] - sel[1]) * 111.32 * Math.cos(Math.toRadians(sel[0]))
                if (tiles > limit) {
                    // Stay in select mode: the next drag replaces the box.
                    coverageStatus.text = String.format(Locale.US,
                        "%.1f × %.1f km needs %d map tiles; the limit is %d. Drag a smaller box.",
                        wKm, hKm, tiles, limit)
                    return@post
                }
                // Measured on the OnePlus 2026-10-20: 0.17-0.63 MB a tile
                // (2-7.5 MB for 12), denser streets at the top end.
                MaterialAlertDialogBuilder(this)
                    .setTitle("Download this area?")
                    .setMessage(String.format(Locale.US,
                        "%.1f × %.1f km, plus 2 km around it so a point anywhere inside has " +
                            "data all round: %d map tiles, about %.0f–%.0f MB.\n\n" +
                            "Kept on the phone for coverage with no signal. It replaces the " +
                            "area you downloaded before, if any.",
                        wKm, hKm, tiles, Math.max(1.0, tiles * 0.2), Math.max(1.0, tiles * 0.65)))
                    .setPositiveButton("Download") { _, _ -> downloadSelectedArea() }
                    .setNegativeButton("Cancel") { _, _ ->
                        if (coverageMap.selectMode) toggleSelectMode()
                    }
                    .setOnCancelListener { if (coverageMap.selectMode) toggleSelectMode() }
                    .show()
            }
        }
    }

    private fun downloadSelectedArea() {
        val sel = coverageMap.currentSelection() ?: return
        if (coverageComputing) return
        coverageComputing = true
        coverageDownloading = true
        // Stays tappable: it is the way to stop the download.
        coverageDownloadButton.text = "Stop download"
        coverageStatus.text = "Downloading Overture buildings and streets…"
        val poll = startCoverageProgressPoll()
        coverageExecutor.execute {
            val json = PythonRnsService.callModule(
                "coverage", "download_area",
                sel[0].toString(), sel[1].toString(), sel[2].toString(), sel[3].toString()
            )
            handler.post {
                coverageComputing = false
                coverageDownloading = false
                coverageDownloadButton.isEnabled = true
                handler.removeCallbacks(poll)
                if (coverageMap.selectMode) toggleSelectMode()
                coverageDownloadButton.text = "Download an area for offline use"
                val obj = try { json?.let { JSONObject(it) } } catch (e: Exception) { null }
                if (obj != null && obj.optBoolean("stopped")) {
                    coverageStatus.text = "Download stopped. Nothing was saved; the area " +
                        "you downloaded before is kept."
                    return@post
                }
                if (obj == null || obj.has("error")) {
                    coverageStatus.text = "Download failed: ${obj?.optString("error") ?: "bridge not up"}"
                    return@post
                }
                Toast.makeText(this, String.format(Locale.US,
                    "Saved %d buildings, %d streets (%d KB, Overture %s)",
                    obj.optInt("buildings"), obj.optInt("roads"), obj.optInt("size_kb"),
                    obj.optString("release")), Toast.LENGTH_LONG).show()
                refreshSavedAreas()
                // Compute at the middle of the new area straight away.
                coverageTx = doubleArrayOf((sel[0] + sel[2]) / 2, (sel[1] + sel[3]) / 2)
                refreshCoverage()
            }
        }
    }

    /** Long-press: compute from there -- and, inside an area the operator
     *  downloaded, offer to delete it instead (the replacement for the old
     *  Saved areas list). The app's own automatic and other-node areas are
     *  replaced without asking, and one of them nearly always surrounds the
     *  phone, so they do not interrupt a long-press. */
    private fun onCoverageLongPress(lat: Double, lon: Double) {
        val here = coverageMap.areasAt(lat, lon)
        Log.d(TAG, "coverage long-press $lat,$lon in areas: " +
            here.joinToString { "${it.kind}:${it.file}" })
        val mine = here.filter { it.kind == "overture" || it.kind == "bundle" }
        if (mine.isEmpty()) {
            coverageTx = doubleArrayOf(lat, lon)
            refreshCoverage()
            return
        }
        val items = arrayOf("Compute coverage from here") + mine.map {
            String.format(Locale.US, "Delete this downloaded area (%d buildings)", it.buildings)
        }
        MaterialAlertDialogBuilder(this)
            .setItems(items) { _, i ->
                if (i == 0) {
                    coverageTx = doubleArrayOf(lat, lon)
                    refreshCoverage()
                } else {
                    confirmDeleteArea(mine[i - 1])
                }
            }
            .show()
    }

    private fun confirmDeleteArea(area: CoverageMapView.SavedArea) {
        MaterialAlertDialogBuilder(this)
            .setMessage(String.format(Locale.US,
                "Delete this downloaded area (%d buildings)? It can be downloaded again.",
                area.buildings))
            .setPositiveButton("Delete") { _, _ ->
                coverageExecutor.execute {
                    PythonRnsService.callModule("coverage", "delete_area", area.file)
                    handler.post { refreshSavedAreas() }
                }
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    /** Show coverage.download_progress() in the status line while a run is
     *  in flight -- an area download, or a compute that is fetching Overture
     *  for a place with no saved area. Stops itself when the run ends; the
     *  caller also removes it. Polled on basemapExecutor because the run
     *  itself occupies coverageExecutor. */
    private fun startCoverageProgressPoll(): Runnable {
        val poll = object : Runnable {
            override fun run() {
                if (!coverageComputing) return
                basemapExecutor.execute {
                    val p = PythonRnsService.callModule("coverage", "download_progress")
                    handler.post {
                        val o = try { p?.let { JSONObject(it) } } catch (e: Exception) { null }
                        if (coverageComputing && o != null && o.optBoolean("active")) {
                            val total = o.optInt("total")
                            coverageStatus.text = if (total > 0)
                                "${o.optString("stage")}… ${o.optInt("done")} of $total"
                            else "${o.optString("stage")}…"
                        }
                    }
                }
                handler.postDelayed(this, 700)
            }
        }
        handler.postDelayed(poll, 700)
        return poll
    }

    private fun refreshSavedAreas() {
        coverageExecutor.execute {
            val json = PythonRnsService.callModule("coverage", "list_areas")
            handler.post {
                val arr = try { json?.let { JSONArray(it) } } catch (e: Exception) { null }
                coverageMap.setAreas(arr)
            }
        }
    }

    /** Streets for orienting the map, fetched for the visible area plus half
     *  a screen around it, and only when the view leaves what was fetched. */
    private fun maybeFetchBasemap(s: Double, w: Double, n: Double, e: Double) {
        val have = basemapBox
        if (have != null && s >= have[0] && w >= have[1] && n <= have[2] && e <= have[3]) return
        if (basemapFetching) return
        val dLat = (n - s) / 2
        val dLon = (e - w) / 2
        val want = doubleArrayOf(s - dLat, w - dLon, n + dLat, e + dLon)
        basemapFetching = true
        basemapExecutor.execute {
            val t0 = android.os.SystemClock.elapsedRealtime()
            val json = PythonRnsService.callModule(
                "coverage", "basemap",
                want[0].toString(), want[1].toString(), want[2].toString(), want[3].toString()
            )
            Log.d(TAG, "basemap in ${android.os.SystemClock.elapsedRealtime() - t0} ms")
            handler.post {
                basemapFetching = false
                val obj = try { json?.let { JSONObject(it) } } catch (e: Exception) { null }
                val roads = obj?.optJSONArray("roads") ?: return@post
                basemapBox = want
                coverageMap.setBasemap(roads, obj.optJSONArray("labels"))
            }
        }
    }

    /**
     * DEBUG BUILDS ONLY: feed a fake fix into the Coverage tab's follower, to
     * test following without a system mock-location provider -- which would
     * move EVERY app's position, ATAK's included, and so broadcast a false
     * position over the mesh. This touches only this tab.
     *
     *   adb shell am broadcast -a io.github.stress5094.customrnsbridge.COVERAGE_FIX \
     *       --es lat 20.9575 --es lon -140.6383
     *
     * And COVERAGE_PEER records a fake PEER position in the bridge's
     * peer-position book (only that book: nothing is sent or shown to ATAK),
     * to test the other-nodes footprints without a second phone:
     *
     *   adb shell am broadcast -a io.github.stress5094.customrnsbridge.COVERAGE_PEER \
     *       --es node test01 --es lat 20.9175 --es lon -140.5733
     *
     * And SETTINGS_SCAN hands the settings-sharing screens a bundle as if the
     * camera had scanned it, to test them with one phone:
     *
     *   adb shell am broadcast -a io.github.stress5094.customrnsbridge.SETTINGS_SCAN \
     *       --es text RTAKS1....
     */
    private var coverageFixHook: android.content.BroadcastReceiver? = null

    private fun registerCoverageFixHook() {
        if (applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE == 0) return
        if (coverageFixHook != null) return
        val r = object : android.content.BroadcastReceiver() {
            override fun onReceive(c: Context, intent: Intent) {
                if (intent.action == "$packageName.SETTINGS_SCAN") {
                    // As if the camera had read it (settings sharing, tested
                    // with one phone): --es text RTAKS1....
                    intent.getStringExtra("text")?.let { shareUi.onScanned(it) }
                    return
                }
                val lat = intent.getStringExtra("lat")?.toDoubleOrNull() ?: return
                val lon = intent.getStringExtra("lon")?.toDoubleOrNull() ?: return
                if (intent.action == "$packageName.COVERAGE_PEER") {
                    val node = intent.getStringExtra("node") ?: return
                    Log.i(TAG, "coverage test peer $node at $lat,$lon")
                    peerExecutor.execute {
                        PythonRnsService.call("_note_peer_position", node, lat.toString(), lon.toString())
                        handler.post { refreshPeers() }
                    }
                    return
                }
                Log.i(TAG, "coverage test fix $lat,$lon")
                coverageLocationListener.onLocationChanged(Location("coverage-test").apply {
                    latitude = lat
                    longitude = lon
                    accuracy = 5f
                    time = System.currentTimeMillis()
                })
            }
        }
        val filter = android.content.IntentFilter("$packageName.COVERAGE_FIX").apply {
            addAction("$packageName.COVERAGE_PEER")
            addAction("$packageName.SETTINGS_SCAN")
        }
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(r, filter, Context.RECEIVER_EXPORTED)
        } else {
            registerReceiver(r, filter)
        }
        coverageFixHook = r
    }

    private fun startFollowingLocation() {
        if (followingLocation || !hasLocationPermission()) return
        val lm = getSystemService(LOCATION_SERVICE) as? LocationManager ?: return
        for (provider in listOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER)) {
            try {
                lm.requestLocationUpdates(provider, FOLLOW_MIN_TIME_MS, FOLLOW_MIN_DISTANCE_M,
                    coverageLocationListener, Looper.getMainLooper())
                followingLocation = true
            } catch (e: SecurityException) {
                // Permission revoked between the check and the call.
            } catch (e: IllegalArgumentException) {
                // This device has no such provider.
            }
        }
    }

    private fun stopFollowingLocation() {
        if (!followingLocation) return
        (getSystemService(LOCATION_SERVICE) as? LocationManager)
            ?.removeUpdates(coverageLocationListener)
        followingLocation = false
    }

    /** Recompute at the live fix if following and it has moved far enough
     *  from the last computed point. A run in progress is left to finish;
     *  its completion calls this again. */
    private fun maybeFollow() {
        if (coverageTx != null || coverageComputing || currentTab != 3) return
        val fix = coverageFix ?: return
        val at = coverageComputedAt
        if (at != null) {
            val d = FloatArray(1)
            Location.distanceBetween(at[0], at[1], fix.latitude, fix.longitude, d)
            if (d[0] < FOLLOW_RECOMPUTE_M) return
        }
        refreshCoverage()
    }

    private fun hasLocationPermission(): Boolean =
        ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION) ==
            PackageManager.PERMISSION_GRANTED ||
            ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_COARSE_LOCATION) ==
            PackageManager.PERMISSION_GRANTED

    /** The freshest cached fix across the providers, or null. A planning tool
     *  tolerates a slightly stale fix better than blocking on a live GPS lock;
     *  ATAK usually keeps one warm on the same phone anyway. */
    private fun lastLocation(): Location? {
        val lm = getSystemService(LOCATION_SERVICE) as? LocationManager ?: return null
        var best: Location? = null
        for (provider in listOf(
            LocationManager.GPS_PROVIDER,
            LocationManager.NETWORK_PROVIDER,
            LocationManager.PASSIVE_PROVIDER
        )) {
            val loc = try {
                lm.getLastKnownLocation(provider)
            } catch (e: SecurityException) {
                null
            } ?: continue
            if (best == null || loc.time > best.time) best = loc
        }
        return best
    }

    private fun fetchMeshView(): JSONObject? = try {
        callPython("get_mesh_view")?.let { JSONObject(it) }
    } catch (e: Exception) {
        Log.w(TAG, "get_mesh_view failed", e)
        null
    }

    private fun renderMesh(view: JSONObject) {
        if (!view.optBoolean("ok", false)) {
            meshNote.text = "Could not build the picture: ${view.optString("error")}"
            meshNote.setTextColor(COLOR_DOWN)
            return
        }
        lastMeshView = view
        meshDiagram.setModel(view)
        renderMeshNote(view)
        renderMeshList(view)
    }

    /** One line saying what the picture is, and what it cannot say. */
    private fun renderMeshNote(view: JSONObject) {
        meshNote.setTextColor(COLOR_IDLE)
        val nodes = view.optJSONArray("nodes")
        if (nodes == null || nodes.length() == 0) {
            meshNote.text = "No other nodes heard yet."
            return
        }
        // Counted from the same rings the picture draws: inner is first-hand,
        // outer is reached through claimed relays (mesh_view.py decides).
        var direct = 0
        var relayed = 0
        for (i in 0 until nodes.length()) {
            if (nodes.getJSONObject(i).optInt("ring", 1) == 1) direct++ else relayed++
        }
        val parts = mutableListOf<String>()
        if (direct > 0) parts.add("$direct directly heard")
        if (relayed > 0) parts.add("$relayed reached through relays")
        meshNote.text = if (parts.isEmpty()) "No other nodes heard yet." else
            "${parts.joinToString(", ")}. Inner ring: first-hand. Outer rings: " +
                "through other nodes -- dashed lines show the route messages take."
    }

    private fun renderMeshList(view: JSONObject) {
        meshListBox.removeAllViews()
        val nodes = view.optJSONArray("nodes") ?: return
        val lines = view.optJSONArray("lines")
        val selected = meshDiagram.selected
        for (i in 0 until nodes.length()) {
            val node = nodes.getJSONObject(i)
            val id = node.optString("node_id")
            val grade = node.optString("grade")
            val row = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dp(8), dp(6), dp(8), dp(6))
                if (id == selected) background = rounded(getColor(R.color.status_highlight), 6)
                setOnClickListener {
                    meshDiagram.selected = if (meshDiagram.selected == id) null else id
                    renderMeshList(view)
                }
            }
            val callsign = node.optString("callsign")
            row.addView(TextView(this).apply {
                text = node.optString("label") +
                    (if (callsign.isNotEmpty()) "  [$callsign]" else "") +
                    "  —  " + gradeWord(grade)
                textSize = 15f
                setTypeface(typeface, Typeface.BOLD)
                setTextColor(meshGradeInk(grade))
            })
            if (lines != null) for (j in 0 until lines.length()) {
                val l = lines.getJSONObject(j)
                if (l.optString("node_id") != id) continue
                row.addView(TextView(this).apply {
                    text = meshLineText(l)
                    textSize = 13f
                    setTextColor(meshGradeInk(l.optString("grade")))
                    setPadding(dp(12), dp(2), 0, 0)
                })
            }
            meshListBox.addView(row)
        }
    }

    /** "FM, direct — heard 12 s ago (FM: …) · 2 of 30 lost". The reason text is
     *  mesh_view's; this adds the radio's name and the counts. */
    private fun meshLineText(l: JSONObject): String {
        val name = when (l.optString("radio")) {
            "rnode" -> "RNode"
            "meshtastic" -> "Meshtastic"
            "fm" -> "FM"
            "wifi" -> "WiFi"
            else -> l.optString("radio")
        }
        val how = if (l.optBoolean("direct")) "direct" else "relayed"
        val counts = when {
            !l.optBoolean("direct") -> ""
            l.isNull("lost") -> " · loss unknown (heard on more than one radio)"
            else -> {
                val lost = l.optInt("lost")
                " · $lost of ${lost + l.optInt("heard")} lost"
            }
        }
        return "$name, $how — ${l.optString("reason")}$counts"
    }

    private fun gradeWord(grade: String) = when (grade) {
        "good" -> "good"
        "weak" -> "weak"
        else -> "gone"
    }

    private fun meshGradeInk(grade: String) = when (grade) {
        "good" -> COLOR_UP
        "weak" -> COLOR_WARN
        else -> COLOR_IDLE
    }

    /**
     * The network key, and the button for changing it.
     *
     * This sits directly under the local node's status rather than behind a
     * settings menu because it is the one setting that silently decides
     * whether anything works at all: two radios with different passphrases are
     * indistinguishable from two radios out of range, and the fingerprint is
     * what tells those apart at a glance.
     */
    private fun buildKeySection(): View {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(10), 0, 0)
        }
        keyLine = TextView(this).apply {
            text = "Network key …"
            textSize = 13f
            setTextColor(COLOR_IDLE)
            setPadding(dp(24), 0, 0, 0)
            layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
        }
        box.addView(keyLine)
        // The buttons that used to sit here moved to buildSettingsControls();
        // three ragged rows of different widths, with Range test orphaned on
        // its own, made the one you need while standing outside the hardest
        // to hit. They are one even grid now.
        return box
    }

    /**
     * Status tab: settings, log control and the restart -- everything you
     * reach for while the node is doing its job, as opposed to the bench
     * tools on the Advanced tab that exist to set up or troubleshoot the
     * hardware underneath it.
     *
     * Even columns rather than right-aligned rows because a full-width tap
     * target is the difference between working and not while walking, and
     * because a ragged edge gives no clue which buttons belong together.
     */
    private fun buildSettingsControls(): View {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(10), 0, 0)
        }

        // The gap only between the two, so the row's outer edges line up with
        // the full-width buttons above and below.
        fun cell(button: Button, start: Int, end: Int) = button.apply {
            layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
                .apply { marginStart = start; marginEnd = end }
        }

        fun row(left: Button, right: Button) = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            addView(cell(left, 0, dp(4)))
            addView(cell(right, dp(4), 0))
        }

        // One button for everything that must match on every phone:
        // passphrase, preset, frequency, power (operator, 2026-11-10). The
        // radio link is opened from the link buttons above, or from the
        // fallback button render() shows while the bridge is down.
        // Joining by QR is the default path: scan to join, show to invite.
        // Typing the six-word key stays available as the fallback.
        box.addView(Ui.tonal(this, "Join a team: scan QR").apply {
            setOnClickListener { shareUi.scanQr() }
        })
        box.addView(row(Ui.outlined(this, "Invite: show QR").apply {
            setOnClickListener { shareUi.showQrShare() }
        }, Ui.outlined(this, "Type the key").apply {
            setOnClickListener { showNetworkSettings(NetPart.KEY) }
        }))

        // Last, away from the thumb, behind a confirmation: it ends the whole
        // run. Restart bridge moved to the Advanced tab (2026-11-10); the app
        // still offers a restart by itself whenever a change needs one.
        box.addView(Ui.danger(this, "Quit app").apply {
            setOnClickListener { confirmQuit() }
        }.apply { (layoutParams as? LinearLayout.LayoutParams)?.topMargin = dp(10) })
        return box
    }

    /**
     * Advanced tab (was "Debug", before that "Radio test"): every bench-only button that exists to set up or
     * troubleshoot the hardware, not to run the mesh -- grouped by what
     * each group actually verifies, with a one-line caption per group
     * rather than a single undifferentiated column of eleven buttons.
     * Section labels reuse the heading style "Nodes"/"Messages"
     * already use on the Status tab instead of inventing a new one.
     */
    private fun buildRadioTestControls(): View {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(16), dp(20), dp(20))
        }

        // The gap only between the two, so the row's outer edges line up with
        // the full-width buttons above and below.
        fun cell(button: Button, start: Int, end: Int) = button.apply {
            layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
                .apply { marginStart = start; marginEnd = end }
        }

        fun row(left: Button, right: Button) = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            addView(cell(left, 0, dp(4)))
            addView(cell(right, dp(4), 0))
        }

        fun full(button: Button) = button.apply { textSize = 12f }

        fun sectionLabel(text: String) = TextView(this).apply {
            this.text = text
            Ui.heading(this)
            setPadding(0, dp(18), 0, dp(2))
        }

        fun sectionCaption(text: String) = TextView(this).apply {
            this.text = text
            textSize = 12f
            setTextColor(COLOR_IDLE)
            setPadding(0, 0, 0, dp(8))
        }

        // Radio and team settings in one obvious place, always shown (not
        // behind Expert mode). The same dialog Home opens when something is
        // wrong, so there is one set of controls, reached two ways.
        box.addView(sectionLabel("Radio and team"))
        box.addView(sectionCaption("Which radio this phone uses, the team key, and the " +
            "setup guide"))
        box.addView(full(Ui.outlined(this, "Radio link: " + RadioLink.label(this)).apply {
            setOnClickListener { showRadioLinkDialog() }
        }))
        box.addView(full(Ui.outlined(this, "Team key").apply {
            setOnClickListener { showNetworkSettings(NetPart.KEY) }
        }))
        box.addView(full(Ui.outlined(this, "Radio settings").apply {
            setOnClickListener { showNetworkSettings(NetPart.RADIO) }
        }))
        box.addView(full(Ui.outlined(this, "Open setup guide").apply {
            setOnClickListener {
                startActivity(Intent(this@MainActivity, OnboardingActivity::class.java)
                    .putExtra(OnboardingActivity.EXTRA_MANUAL, true))
            }
        }))
        box.addView(full(Ui.outlined(this, "Put the radio to sleep").apply {
            setOnClickListener { flashUi.sleepFromMore() }
        }))

        // Auto-erase (security): wipe every setting and key on a timer, for a
        // phone that may be lost or captured.
        box.addView(rememberSearchTarget("adv_auto_erase", 1,
            sectionLabel("Privacy")))
        box.addView(sectionCaption("Erases every setting and key on this phone after the " +
            "chosen time, or after that long with no peer heard. For a phone that may be lost."))
        var wipeLoading = true
        var deadmanS = 0
        var silenceS = 0
        fun wipeLabel(s: Int) = eraseDurationLabel(s)
        fun saveWipe() = executor.execute {
            callPython("set_wipe_policy", deadmanS.toString(), silenceS.toString())
        }
        val deadmanSwitch = com.google.android.material.materialswitch.MaterialSwitch(this).apply {
            text = "Erase all settings after a set time"
        }
        val deadmanDuration = Ui.outlined(this, "after: off").apply { textSize = 12f }
        val silenceSwitch = com.google.android.material.materialswitch.MaterialSwitch(this).apply {
            text = "Erase all settings if no peer is heard after a set time"
        }
        val silenceDuration = Ui.outlined(this, "after: off").apply { textSize = 12f }
        deadmanSwitch.setOnCheckedChangeListener { _, on ->
            if (wipeLoading) return@setOnCheckedChangeListener
            deadmanS = if (on) 24 * 3600 else 0
            deadmanDuration.text = "after: " + wipeLabel(deadmanS)
            saveWipe()
        }
        silenceSwitch.setOnCheckedChangeListener { _, on ->
            if (wipeLoading) return@setOnCheckedChangeListener
            silenceS = if (on) 3600 else 0
            silenceDuration.text = "after: " + wipeLabel(silenceS)
            saveWipe()
        }
        deadmanDuration.setOnClickListener {
            pickDuration { s ->
                deadmanS = s
                deadmanDuration.text = "after: " + wipeLabel(s)
                saveWipe()
            }
        }
        silenceDuration.setOnClickListener {
            pickDuration { s ->
                silenceS = s
                silenceDuration.text = "after: " + wipeLabel(s)
                saveWipe()
            }
        }
        box.addView(deadmanSwitch)
        box.addView(deadmanDuration)
        box.addView(silenceSwitch)
        box.addView(silenceDuration)
        executor.execute {
            val policy = callPython("get_wipe_policy")?.let { JSONObject(it) }
            handler.post {
                deadmanS = policy?.optInt("deadman_s", 0) ?: 0
                silenceS = policy?.optInt("silence_s", 0) ?: 0
                deadmanSwitch.isChecked = deadmanS > 0
                silenceSwitch.isChecked = silenceS > 0
                deadmanDuration.text = "after: " + wipeLabel(deadmanS)
                silenceDuration.text = "after: " + wipeLabel(silenceS)
                wipeLoading = false
            }
        }

        // Advanced features (operator, 2026-11-10): one switch that hides the
        // settings a normal user never needs -- the link force buttons below,
        // and in Radio link the WiFi mesh, custom FM, the no-PTT cable and
        // receive-only test mode. It only hides them; values already set stay.
        box.addView(sectionLabel("Expert mode"))
        box.addView(sectionCaption("One switch for everything a normal user never needs: the Share and " +
            "Tracker tabs, link forcing, status detail, WiFi mesh and FM tone settings"))
        // The Tracker tab is an extra destination, so it is shown only while
        // this switch is on. Rebuilt at
        // runtime because the tab bar already exists by the time either is
        // tapped.
        fun renderFlashTab() {
            if (!::nav.isInitialized) return
            val on = RadioLink.advancedEnabled(this@MainActivity) &&
                TrackerSetupUi.enabled(this@MainActivity)
            nav.menu.findItem(5).isVisible = on
            // Share follows the same switch, but is not gated by the
            // tracker-flashing toggle.
            val shareOn = RadioLink.shareTabEnabled(this@MainActivity)
            nav.menu.findItem(4).isVisible = shareOn
            // Turning it off while standing on the tab would otherwise leave
            // the page showing with no way back to it.
            if (!on && currentTab == 5) showTab(1)
            if (!shareOn && currentTab == 4) showTab(1)
        }
        val advancedSwitch = com.google.android.material.materialswitch.MaterialSwitch(this).apply {
            text = "Expert mode"
            isChecked = RadioLink.advancedEnabled(this@MainActivity)
            setOnCheckedChangeListener { _, on ->
                RadioLink.setAdvancedEnabled(this@MainActivity, on)
                advancedBox.visibility = if (on) View.VISIBLE else View.GONE
                renderFlashTab()
            }
        }
        box.addView(rememberSearchTarget("adv_advanced_features", 1, advancedSwitch))
        advancedBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            visibility = if (RadioLink.advancedEnabled(this@MainActivity)) View.VISIBLE else View.GONE
        }
        advancedBox.addView(sectionLabel("Display"))
        val statusDetailsSwitch =
            com.google.android.material.materialswitch.MaterialSwitch(this).apply {
                text = "Show detailed status on the Home tab"
                isChecked = RadioLink.statusDetails(this@MainActivity)
                setOnCheckedChangeListener { _, on ->
                    RadioLink.setStatusDetails(this@MainActivity, on)
                }
            }
        advancedBox.addView(rememberSearchTarget("adv_status_details", 1, statusDetailsSwitch))
        advancedBox.addView(TextView(this).apply {
            text = "The Share tab (Expert mode) sends radio settings to the team over WiFi, or " +
                "from a settings server: LoRa preset, frequency and power, FM " +
                "settings, the coverage model, and optionally the passphrase. " +
                "One phone hosts; each phone approves a change with its own PIN " +
                "(or trusts the host), and everyone switches at the same moment. " +
                "Nothing is sent over the radio. Share settings and Scan QR on the " +
                "Home tab work without it."
            textSize = 12f
            setTextColor(COLOR_IDLE)
            setPadding(0, 0, 0, dp(8))
        })
        advancedBox.addView(TextView(this).apply {
            text = "Link"
            textSize = 13f
            setPadding(0, dp(8), 0, dp(2))
        })
        val overrideRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        fun applyOverride(value: String) {
            RadioLink.setLinkOverride(this@MainActivity, value)
            executor.execute { callPython("set_link_override", value) }
        }
        // "Auto" applies at once: it is the recovery choice. Forcing can
        // strand a node on a dead link (the 2026-09-26 field test's 7-minute
        // stall), so it takes a second, explicit tap on a dialog.
        for ((label, value) in listOf("Auto" to "auto", "Force LoRa" to "lora",
                                      "Force FM" to "fm", "Force WiFi" to "wifi")) {
            val b = Ui.outlined(this, label).apply {
                textSize = 12f
                minWidth = 0
                minimumWidth = 0
                setPadding(dp(4), paddingTop, dp(4), paddingBottom)
                layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
                    .apply { marginEnd = dp(4) }
                setOnClickListener {
                    if (value == "auto") {
                        applyOverride(value)
                    } else {
                        val name = linkName(value)
                        MaterialAlertDialogBuilder(this@MainActivity)
                            .setTitle("Force $name?")
                            .setMessage("Automatic failover will be suspended until you " +
                                "tap Auto again, even if $name stops working.")
                            .setPositiveButton(label) { _, _ -> applyOverride(value) }
                            .setNegativeButton("Cancel", null)
                            .show()
                    }
                }
            }
            overrideButtons.add(Triple(label, value, b))
            overrideRow.addView(b)
        }
        advancedBox.addView(rememberSearchTarget("adv_link", 1, overrideRow))
        overrideNote = TextView(this).apply {
            textSize = 12f
            setTextColor(COLOR_IDLE)
        }
        advancedBox.addView(overrideNote)
        box.addView(advancedBox)

        // The log moved here from Status (operator, 2026-10-22): it is for
        // troubleshooting, and it records from start-up whatever this says.
        advancedBox.addView(sectionLabel("Log"))
        advancedBox.addView(sectionCaption("Everything the bridge reports, to a file you can export"))
        logToggle = Ui.outlined(this, "Start log").apply {
            setOnClickListener {
                if (LogRecorder.isRecording()) {
                    LogRecorder.stop()
                    Toast.makeText(this@MainActivity, "Log stopped", Toast.LENGTH_SHORT).show()
                } else {
                    // Starts a fresh file rather than appending, so "start log"
                    // means a run that begins here.
                    LogRecorder.start(applicationContext)
                    Toast.makeText(this@MainActivity, "Recording a new log", Toast.LENGTH_SHORT)
                        .show()
                }
                renderLog()
            }
        }

        advancedBox.addView(rememberSearchTarget("adv_log", 1,
            row(logToggle, Ui.outlined(this, "Export").apply {
                setOnClickListener { exportLog() }
            })))
        logLine = TextView(this).apply {
            text = "Log …"
            textSize = 13f
            setTextColor(COLOR_IDLE)
            setPadding(0, dp(6), 0, 0)
        }
        advancedBox.addView(logLine)

        advancedBox.addView(sectionLabel("Link diagnostics"))
        advancedBox.addView(sectionCaption("Coverage and distance checks over the live mesh"))
        surveyButton = Ui.tonal(this, "Survey").apply {
            setOnClickListener { toggleSurvey() }
        }
        rangeButton = Ui.tonal(this, "Range test").apply {
            setOnClickListener { toggleRangeTest() }
        }
        advancedBox.addView(rememberSearchTarget("adv_diagnostics", 1, row(surveyButton, rangeButton)))
        // No separate Export button (2026-11-10): stopping a range test saves
        // the CSV to Downloads by itself. The CSV is app-private, and the
        // walking phone -- the one whose own GPS makes its distances the
        // trustworthy ones -- ends the walk out of adb range.
        rangeLine = TextView(this).apply {
            textSize = 13f
            setTextColor(COLOR_IDLE)
            setPadding(0, dp(4), 0, 0)
            visibility = View.GONE
        }
        advancedBox.addView(rangeLine)
        surveyLine = TextView(this).apply {
            textSize = 13f
            setTextColor(COLOR_IDLE)
            setPadding(0, dp(4), 0, 0)
            visibility = View.GONE
        }
        advancedBox.addView(surveyLine)

        // THE FM BENCH BUTTONS LIVED HERE until 2026-10-01: a codec2
        // self-test, FM TX/RX tests, an FM chat screen, and a "beacon burst"
        // group that reused the production code/symbol-rate/lead-in with a
        // known beacon-sized payload. NOT restored with the FM transport
        // itself, and the one worth restoring is the last: the cheap TX/RX
        // buttons used a much smaller, faster code than the live beacon loop,
        // so a pass there said nothing about whether the beacon's ~5x-longer
        // burst survived the same channel. A bench button must send the SHAPE
        // the link actually sends -- which now means asking fm_link for the
        // live operating point, the way FmAudioBridgeService does, rather than
        // carrying numbers of its own. See the FM bench notes.
        //
        // The test tone survives: it is a plain Kotlin sine generator with no
        // dependency on the FM stack, and it is how a VOX/threshold cable's
        // dial gets set against a steady signal instead of being judged off
        // single short bursts.
        // Only while FM is in use: the tone tests the FM cable.
        audioBench = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            visibility = if (RadioLink.fmInUse(this@MainActivity)) View.VISIBLE else View.GONE
        }
        audioBench.addView(sectionLabel("Audio bench"))
        audioBench.addView(sectionCaption(
            "Verify the cable's audio path, no mesh traffic"))
        audioBench.addView(full(Ui.outlined(this, "Test tone (10 s)").apply {
            setOnClickListener { runTestTone() }
        }))
        advancedBox.addView(audioBench)

        // Moved from the Status tab (2026-11-10). Rarely needed by hand: the
        // app offers a restart itself whenever a change needs one.
        advancedBox.addView(sectionLabel("Bridge"))
        advancedBox.addView(sectionCaption("Stops the radio, ATAK connection and mesh, then starts again"))
        advancedBox.addView(rememberSearchTarget("adv_bridge", 1,
            Ui.danger(this, "Restart bridge").apply {
                setOnClickListener { confirmRestart() }
            }))

        return box
    }

    private fun linkName(link: String) = when (link) {
        "wifi" -> "WiFi"
        "fm" -> "FM"
        "auto" -> "Auto"
        else -> "LoRa"
    }

    /** The Advanced tab's force buttons: "*" marks the one chosen. They do
     * nothing useful until two links are built, so they say so then. */
    private fun renderOverrideButtons(override: String, twoLinks: Boolean) {
        if (overrideButtons.isEmpty()) return
        for ((label, value, b) in overrideButtons) {
            b.text = if (override == value) "* $label" else label
            b.isEnabled = twoLinks
        }
        overrideNote.text = if (twoLinks) "* marks the current choice. Auto lets " +
            "the app fail over and back by itself."
            else "Only one link is set up, so there is nothing to force."
    }


    /**
     * The permissions are asked for here rather than in the bridge service
     * because only an Activity can ask. Denying them is survivable -- the
     * dialog still opens, and USB still works -- so a refusal must not become
     * a dead end.
     */
    private fun showRadioLinkDialog() {
        if (!RadioLinkDialog.hasPermissions(this)) {
            requestBluetoothPermissions(REQ_BLUETOOTH)
            return
        }
        openRadioLinkDialog()
    }

    private fun openRadioLinkDialog() {
        RadioLinkDialog(this) { changed ->
            // Redraw now so the link buttons show "(restart to apply)".
            handler.removeCallbacks(refresh)
            handler.post(refresh)
            // THE FM LINK CANNOT HEAR ANYTHING WITHOUT RECORD_AUDIO, and only
            // an Activity can ask -- FmAudioBridgeService logs the refusal
            // explicitly because otherwise it presents as "No audio" on the
            // status screen, which is identical to an unplugged cable and is
            // where anyone would look first. Asked the moment FM is selected
            // rather than at the first burst, so the dialog lands while the
            // operator is still in the settings they just changed.
            if (RadioLink.fmInUse(this) && !hasRecordAudio()) {
                restartAfterRecordAudio = changed
                ActivityCompat.requestPermissions(
                    this, arrayOf(Manifest.permission.RECORD_AUDIO),
                    REQ_RECORD_AUDIO_FM)
                return@RadioLinkDialog
            }
            if (changed) confirmRestart()
        }.show()
    }

    private fun hasRecordAudio() =
        ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED

    // Whether the radio-link change that triggered the microphone request also
    // needs a restart. Held across the permission round trip rather than
    // restarting first, so the operator answers one dialog at a time -- and so
    // a grant is in place before the process comes back up and the FM service
    // opens its sound card.
    private var restartAfterRecordAudio = false

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_RECORD_AUDIO_FM) {
            val granted = grantResults.isNotEmpty() &&
                grantResults.all { it == PackageManager.PERMISSION_GRANTED }
            if (!granted) {
                // SURVIVABLE, and said rather than enforced: the operator may
                // have selected FM as a backup on a node whose LoRa link is
                // fine, and refusing to save the setting over a permission
                // would be worse than a link that reports it cannot hear.
                Toast.makeText(
                    this,
                    "Without microphone permission the FM link can transmit " +
                        "but will never hear anything",
                    Toast.LENGTH_LONG
                ).show()
            }
            if (restartAfterRecordAudio) {
                restartAfterRecordAudio = false
                confirmRestart()
            }
            return
        }
        if (requestCode == REQ_LOCATION) {
            if (grantResults.isNotEmpty() &&
                grantResults.any { it == PackageManager.PERMISSION_GRANTED }
            ) {
                // Now that a provider is available, run the deferred compute.
                refreshCoverage()
            } else {
                coverageStatus.text =
                    "Location permission denied — coverage cannot be computed."
            }
            return
        }
        if (requestCode != REQ_BLUETOOTH) return
        if (grantResults.isEmpty() ||
            grantResults.any { it != PackageManager.PERMISSION_GRANTED }
        ) {
            Toast.makeText(
                this,
                "Without Bluetooth permission this app can only reach the radio by cable",
                Toast.LENGTH_LONG
            ).show()
        }
        openRadioLinkDialog()
    }

    /**
     * Stop everything and come back up, equivalent to force-stopping from
     * Android settings and tapping the icon again.
     *
     * Earns its place because of a real failure: on 2026-08-16 a node's
     * receiver hung -- still transmitting, hearing nothing, no error logged,
     * interface still reporting online -- and the only thing that cleared it
     * was restarting the process. Without this button that means finding the
     * app in Android settings, which is not a thing anyone will do correctly
     * while a bench is running.
     */
    private fun confirmRestart() {
        MaterialAlertDialogBuilder(this)
            .setTitle("Restart bridge")
            .setMessage(
                "Stops the radio, ATAK connection and mesh, then starts again. " +
                        "Takes a few seconds, and any message waiting to be " +
                        "acknowledged is lost."
            )
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Restart") { _, _ -> restartApp() }
            .show()
    }

    /**
     * Quit: stop everything and end the process, so the app does not have to be
     * force-closed from Android settings after a bench session.
     */
    private fun confirmQuit() {
        MaterialAlertDialogBuilder(this)
            .setTitle("Quit app")
            .setMessage(
                "Stops the radio link, the ATAK connection and the mesh, and ends " +
                        "the app completely. Any message waiting to be acknowledged " +
                        "is lost. Open the app again to start it."
            )
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Quit") { _, _ -> quitApp() }
            .show()
    }

    private fun quitApp() {
        Log.i(TAG, "quit requested from UI, pid ${android.os.Process.myPid()} exiting")
        // Every service is stopped explicitly, and for the reason restartApp()
        // gives: none of them overrides onStartCommand, so all are START_STICKY
        // and Android would resurrect them after the process dies -- the app
        // would "quit" and then reappear in the notification shade, holding the
        // USB port again.
        LogRecorder.stop()
        RadioLink.stopBridgeServices(this)
        stopService(Intent(this, CotTakServerBridgeService::class.java))

        // THEN WAIT before killing the process, and the wait is the point. The
        // stops above are queued onto this thread; each service's onDestroy is
        // what drops CM108 PTT (FmAudioBridgeService.closeLink() unkeys first).
        // Killing the process immediately can skip that, and a radio left keyed
        // does not just lose a message -- it holds the channel against every
        // node until the cable is unplugged. This runs after those onDestroy
        // calls because it is queued behind them on the same thread.
        finishAndRemoveTask()
        handler.postDelayed({
            android.os.Process.killProcess(android.os.Process.myPid())
        }, QUIT_GRACE_MS)
    }

    private var repairAsked = false

    /**
     * A saved Bluetooth radio that is not paired with this phone any more, with
     * a radio on the cable. That is what is left after a board is reflashed or
     * switched between tracker and phone radio: the phone's saved link still
     * points at it, Android raises its own pairing prompt that nothing answers,
     * and the app loops. Offer to re-pair it with the cable flow, which gets
     * the code from the radio itself. If the app switched to the cable for that
     * on a previous start, run the pairing now.
     */
    @android.annotation.SuppressLint("MissingPermission")
    private fun checkRadioPairing() {
        if (!RadioLinkDialog.hasPermissions(this)) return
        if (RadioLink.repairPending(this)) {
            RadioLink.setRepairPending(this, false)
            if (RnodeId.onUsbCable(this) != null) startRepair()
            return
        }
        if (repairAsked || !RadioLink.isBluetooth(this) || RadioLink.isMeshtastic(this)) return
        val addr = RadioLink.bleAddress(this) ?: return
        val adapter = try {
            (getSystemService(BLUETOOTH_SERVICE) as android.bluetooth.BluetoothManager).adapter
        } catch (e: Exception) { null } ?: return
        // Android reports every device as BOND_NONE while the adapter itself
        // is off, indistinguishable here from "really unpaired" -- do not
        // offer to re-pair a radio just because this PHONE's own Bluetooth
        // happens to be off right now (review finding 1).
        if (!adapter.isEnabled) return
        val dev = try { adapter.getRemoteDevice(addr) } catch (e: Exception) { null } ?: return
        if (dev.bondState == android.bluetooth.BluetoothDevice.BOND_BONDED) return
        val onCable = RnodeId.onUsbCable(this) ?: return
        // Two boards on one bench is the normal case (RnodeId's kdoc): the
        // board on the cable right now might not be the one this phone is
        // missing a pairing for. Only offer to re-pair when the firmware's
        // own advertised id for the saved radio matches the cabled board's.
        val expectedId = RnodeId.fromBleName(RadioLink.bleName(this))
        if (expectedId != null && expectedId != onCable) return
        repairAsked = true
        MaterialAlertDialogBuilder(this)
            .setTitle("Re-pair the radio?")
            .setMessage(
                "The radio this phone uses over Bluetooth " +
                    "(${RadioLink.bleName(this) ?: addr}) is not paired with this " +
                    "phone any more. That happens after a board is reflashed or " +
                    "switched between tracker and phone radio.\n\n" +
                    "A radio is on the USB cable now (Node ID $onCable). The app " +
                    "will switch to the cable, restart, then pair it and enter " +
                    "the pairing code itself.")
            .setNegativeButton("Not now", null)
            .setPositiveButton("Re-pair") { _, _ ->
                RadioLink.setTransport(this, RadioLink.TRANSPORT_USB)
                RadioLink.setRepairPending(this, true)
                restartApp()
            }
            .show()
    }

    /** The same flow as Radio link > Switch to Bluetooth, started by the app. */
    private fun startRepair() {
        BluetoothSetup(this) { address, name ->
            RadioLink.setTransport(this, RadioLink.TRANSPORT_BLE)
            RadioLink.setBleDevice(this, address, name)
            RadioLink.setRadioFirmware(this, RadioLink.RADIO_RNODE)
            confirmRestart()
        }.start(afterRestart = true)
    }

    private fun restartApp() {
        // Logged before LogRecorder itself stops, so the outgoing file's last
        // line says why it ends rather than just going silent -- the new
        // process's own log (started automatically in onCreate()) names this
        // file in turn, so the two can be read as one continuous run.
        Log.i(TAG, "bridge restart requested from UI, pid " +
                "${android.os.Process.myPid()} exiting -- log continues in next run")
        // Stopped explicitly rather than left to die with the process. Neither
        // service overrides onStartCommand, so both are START_STICKY and
        // Android would resurrect them into the process we are trying to
        // replace -- with the USB port still held by the old instance, which
        // is exactly the state this button exists to escape.
        LogRecorder.stop()
        RadioLink.stopBridgeServices(this)
        stopService(Intent(this, CotTakServerBridgeService::class.java))

        // Handed to a trampoline in another process, which kills this one and
        // then launches the app fresh. Doing it here cannot work: whatever
        // starts the new activity has to outlive the death of this process.
        // An AlarmManager PendingIntent was tried first and quit without ever
        // coming back -- an alarm firing into a dead app is a background
        // activity start, blocked since Android 10. See RestartActivity.
        startActivity(
            Intent(this, RestartActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                .putExtra(RestartActivity.EXTRA_PID, android.os.Process.myPid())
        )
    }

    /**
     * Preset, frequency and power.
     *
     * Next to the passphrase because the two failures are the same failure:
     * get either wrong on one device and it goes silent, looking exactly like
     * a dead radio or a peer out of range. The status screen prints both
     * settings on every node so they can be read side by side, which is the
     * only quick way to tell "misconfigured" from "broken".
     */
    /**
     * Network settings (operator, 2026-11-10): passphrase, preset, frequency
     * and power in one dialog -- the things every phone must match. Replaces
     * the separate Passphrase and LoRa settings dialogs.
     *
     * THE PASSPHRASE IS MASKED, WITH AN EYE TO SHOW IT. It is a group secret
     * that has to be read out or copied onto other phones, so it must stay
     * readable on demand -- but not by default, on a screen someone else can
     * see. (It used to be shown in plain text whenever the dialog opened.)
     */
    /** Which part of the network settings a dialog shows. [BOTH] is what the fix
     *  cards and the setup guide open; the focused ones are reached from Home
     *  ("Type the key") and More. */
    private enum class NetPart { BOTH, KEY, RADIO }

    private fun showNetworkSettings(part: NetPart = NetPart.BOTH) {
        executor.execute {
            val config = try {
                JSONObject(callPython("get_radio_config") ?: "{}")
                    .takeIf { it.has("presets") }
            } catch (e: Exception) {
                null
            }
            val current = callPython("get_mesh_passphrase") ?: ""
            handler.post {
                if (config == null) {
                    Toast.makeText(this, "Network settings are unavailable until the " +
                        "bridge is running", Toast.LENGTH_LONG).show()
                } else {
                    buildNetworkDialog(config, current, part)
                }
            }
        }
    }

    private fun buildNetworkDialog(config: JSONObject, currentPassphrase: String,
                                   part: NetPart = NetPart.BOTH) {
        val showKey = part != NetPart.RADIO
        val showRadio = part != NetPart.KEY
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(12), dp(24), 0)
        }
        val passBox = com.google.android.material.textfield.TextInputLayout(this).apply {
            endIconMode = com.google.android.material.textfield.TextInputLayout.END_ICON_PASSWORD_TOGGLE
        }
        val passField = com.google.android.material.textfield.TextInputEditText(passBox.context).apply {
            // No setSingleLine() here: it swaps the password masking for a
            // single-line transformation and the text shows in clear. A
            // password field is single-line already. (Caught on the phone,
            // 2026-11-10.)
            maxLines = 1
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD or
                InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            hint = "shared passphrase"
            setText(currentPassphrase)
        }
        passBox.addView(passField)
        val passNote = TextView(this).apply {
            text = "Tap the eye to show it. A new passphrase starts a new network: " +
                "every phone needs the same one."
            textSize = 12f
            setTextColor(COLOR_IDLE)
        }
        // Next to the field rather than a third dialog button: three buttons
        // stack on a phone and the third falls off the bottom.
        val newPassButton = Ui.textButton(this, "New passphrase")
        if (showKey) {
            layout.addView(fieldHeading(if (part == NetPart.KEY) "Team key" else "Passphrase", top = 0))
            layout.addView(passBox)
            layout.addView(passNote)
            layout.addView(newPassButton)
        }

        val readRadio: () -> Triple<String, String, String>? =
            if (showRadio) addRadioFields(layout, config) else { { null } }
        // Not offered for a Meshtastic board: that link never carried the
        // Reticulum header, so there is nothing to switch.
        val readRaw: () -> Boolean? =
            if (showRadio && !RadioLink.isMeshtastic(this)) addRawTxSwitch(layout, config)
            else { { null } }

        if (showRadio && RadioLink.isMeshtastic(this)) {
            layout.addView(Ui.outlined(this, "Meshtastic board settings…").apply {
                setOnClickListener {
                    MeshBoardDialog(
                        this@MainActivity,
                        { method, args -> callPython(method, *args) },
                        onEditAppRadio = { showAppRadioDialog() }
                    ).show()
                }
            })
        }
        layout.addView(TextView(this).apply {
            text = when (part) {
                NetPart.KEY -> "Every phone on the team needs the same key. Show the QR to " +
                    "another phone, or tell them the words."
                NetPart.RADIO -> "Every phone must match these: compare the Network key " +
                    "line on the Home tab. The frequency must be legal where you are."
                NetPart.BOTH -> "Every phone must match all of these: compare the Network " +
                    "key line on the Home tab. The frequency must be legal where you are."
            }
            textSize = 12f
            setTextColor(COLOR_IDLE)
            setPadding(0, dp(12), 0, 0)
        })

        val dialog = MaterialAlertDialogBuilder(this)
            .setTitle(when (part) {
                NetPart.KEY -> "Team key"
                NetPart.RADIO -> "Radio settings"
                NetPart.BOTH -> "Network settings"
            })
            .setView(ScrollView(this).apply { addView(layout) })
            .setPositiveButton("Apply", null)     // wired below so it can stay open
            .setNegativeButton("Cancel", null)
            .create()
        dialog.setOnShowListener {
            // Fills the field only; Apply still has to be pressed, so a stray
            // tap cannot re-key a phone off its team.
            newPassButton.setOnClickListener {
                executor.execute {
                    val made = callPython("generate_mesh_passphrase")
                    handler.post {
                        if (made.isNullOrEmpty()) {
                            Toast.makeText(this, "Could not make a passphrase",
                                Toast.LENGTH_LONG).show()
                        } else {
                            passField.setText(made)
                            passField.setSelection(made.length)
                            passNote.text = "New passphrase filled in (tap the eye to read " +
                                "it). Apply starts a new network: every other phone needs " +
                                "these same words, typed or shared by QR code."
                        }
                    }
                }
            }
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                if (!showKey) {
                    dialog.dismiss()
                    readRadio()?.let { (preset, freq, power) -> applyRadio(preset, freq, power) }
                    readRaw()?.let { applyRawTx(it) }
                    return@setOnClickListener
                }
                val entered = passField.text.toString().trim()
                if (entered.isEmpty()) {
                    // An empty passphrase derives a valid key every install
                    // shares: worse than none, because it looks like encryption.
                    passBox.error = "Cannot be empty"
                    return@setOnClickListener
                }
                val proceed = {
                    dialog.dismiss()
                    if (entered != currentPassphrase) applyPassphrase(entered)
                    readRadio()?.let { (preset, freq, power) -> applyRadio(preset, freq, power) }
                    readRaw()?.let { applyRawTx(it) }
                }
                if (entered == currentPassphrase) {
                    proceed()
                    return@setOnClickListener
                }
                // A typed passphrase that is guessable by someone recording the
                // radio is refused outright, not merely warned about. If the
                // bridge cannot say, it proceeds as before.
                executor.execute {
                    val weak = try {
                        JSONObject(callPython("passphrase_strength", entered) ?: "{}")
                            .optBoolean("weak", false)
                    } catch (e: Exception) {
                        false
                    }
                    handler.post {
                        if (!weak) {
                            proceed()
                        } else {
                            passBox.error = "Too weak — will not be applied"
                            MaterialAlertDialogBuilder(this)
                                .setTitle("Passphrase too weak")
                                .setMessage("This passphrase is guessable by someone " +
                                    "recording the radio, so it will not be applied. " +
                                    "Tap 'New passphrase' for a strong one, or type a " +
                                    "longer, random phrase.")
                                .setPositiveButton("Go back", null)
                                .show()
                        }
                    }
                }
            }
        }
        dialog.show()
    }

    private fun fieldHeading(text: String, top: Int = 12) = TextView(this).apply {
        this.text = text
        textSize = 12f
        setTextColor(COLOR_HEADING)
        setPadding(0, dp(top), 0, 0)
    }

    /**
     * Preset, frequency and power fields, added to [layout]. Returns a reader
     * giving (preset, frequency, power) when any of them changed, else null --
     * so Apply only touches the radio when the operator changed it.
     */
    private fun addRadioFields(layout: LinearLayout, config: JSONObject): () -> Triple<String, String, String>? {
        val presetsJson = config.optJSONArray("presets")
        val presets = (0 until (presetsJson?.length() ?: 0))
            .map { presetsJson!!.optString(it) }
        // Shown instead of the bare names, and indexed identically: the value
        // sent back is still `presets[position]`. Falls back to the names if an
        // older bridge does not supply labels.
        val labelsJson = config.optJSONArray("preset_labels")
        val presetLabels = (0 until (labelsJson?.length() ?: 0))
            .map { labelsJson!!.optString(it) }
            .takeIf { it.size == presets.size } ?: presets
        // A list rather than free entry: spreading factor, bandwidth and coding
        // rate only make sense as a set. The names are Meshtastic's.
        layout.addView(fieldHeading("LoRa preset"))
        val presetSpinner = Spinner(this).apply {
            adapter = ArrayAdapter(
                this@MainActivity, android.R.layout.simple_spinner_dropdown_item,
                presetLabels)
            setSelection(presets.indexOf(config.optString("preset")).coerceAtLeast(0))
        }
        layout.addView(presetSpinner)
        layout.addView(fieldHeading("Frequency (MHz)"))
        val freq0 = config.optString("frequency_mhz")
        val freqField = EditText(this).apply {
            inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
            setSingleLine()
            setText(freq0)
        }
        layout.addView(freqField)
        // From Python: 37 for an RNode, 30 for a Meshtastic board.
        layout.addView(fieldHeading("Transmit power (dBm, max ${config.optInt("txpower_max_dbm", 37)})"))
        val power0 = config.optInt("txpower_dbm").toString()
        val powerField = EditText(this).apply {
            inputType = InputType.TYPE_CLASS_NUMBER
            setSingleLine()
            setText(power0)
        }
        layout.addView(powerField)
        return {
            val preset = presets.getOrElse(presetSpinner.selectedItemPosition) { "" }
            val freq = freqField.text.toString().trim()
            val power = powerField.text.toString().trim()
            if (preset == config.optString("preset") && freq == freq0 && power == power0) null
            else Triple(preset, freq, power)
        }
    }

    /**
     * The app's own preset, frequency and power. For an RNode they go to the
     * radio; for a Meshtastic board they are the source of its managed profile
     * ("Use the app's settings"), so they must be editable there too.
     */
    private fun showAppRadioDialog() {
        executor.execute {
            val config = try {
                JSONObject(callPython("get_radio_config") ?: "{}")
            } catch (e: Exception) {
                null
            }
            handler.post {
                if (config == null) {
                    Toast.makeText(this, "Radio settings unavailable", Toast.LENGTH_LONG).show()
                } else {
                    buildRadioDialog(config).show()
                }
            }
        }
    }

    /** Radio fields alone -- opened from the Meshtastic board dialog's
     *  "App's radio settings", which are the source of its managed profile. */
    private fun buildRadioDialog(config: JSONObject): AlertDialog {
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(12), dp(24), 0)
        }
        val readRadio = addRadioFields(layout, config)
        layout.addView(TextView(this).apply {
            text = "Every node must match. Must be legal where you are — " +
                    "receiving is not transmitting."
            textSize = 12f
            setTextColor(COLOR_IDLE)
            setPadding(0, dp(12), 0, 0)
        })
        return MaterialAlertDialogBuilder(this)
            .setTitle("Radio settings")
            .setView(layout)
            .setPositiveButton("Apply") { _, _ ->
                readRadio()?.let { (preset, freq, power) -> applyRadio(preset, freq, power) }
            }
            .setNegativeButton("Cancel", null)
            .create()
    }

    /**
     * "Send LoRa without the Reticulum header" (rns_bridge._lora_raw_tx). Added
     * to [layout]; the reader returns the new value only when it changed.
     *
     * Every phone receives both formats whatever this says, so turning it on
     * is safe once every phone and tracker in the group runs a build that has
     * this switch -- and NOT before: a phone or tracker on an older build
     * cannot hear what this phone sends with it on.
     */
    private fun addRawTxSwitch(layout: LinearLayout, config: JSONObject): () -> Boolean? {
        val initial = config.optBoolean("lora_raw_tx", false)
        val sw = com.google.android.material.materialswitch.MaterialSwitch(this).apply {
            text = "Send LoRa without the Reticulum header"
            isChecked = initial
            setPadding(0, dp(12), 0, 0)
        }
        layout.addView(sw)
        layout.addView(TextView(this).apply {
            text = "Saves 19 bytes on every LoRa packet: measured 12% less airtime for a " +
                "position report, 26% for an acknowledgement. Turn on only when every phone and tracker in the group has " +
                "been updated: older ones cannot hear packets sent this way."
            textSize = 12f
            setTextColor(COLOR_IDLE)
        })
        return { if (sw.isChecked != initial) sw.isChecked else null }
    }

    private fun applyRawTx(enabled: Boolean) {
        executor.execute {
            val now = callPython("set_lora_raw_tx", if (enabled) "1" else "0")
            handler.post {
                Toast.makeText(
                    this,
                    if (now == "True" || now == "true")
                        "LoRa packets now sent without the Reticulum header"
                    else "LoRa packets now sent inside a Reticulum packet",
                    Toast.LENGTH_LONG
                ).show()
            }
        }
    }

    private fun applyRadio(preset: String, frequencyMhz: String, txPower: String) {
        Toast.makeText(this, "Applying…", Toast.LENGTH_SHORT).show()
        executor.execute {
            val problem = callPython("set_radio_config", preset, frequencyMhz, txPower)
            handler.post {
                // Python returns "" on success and the reason otherwise, so an
                // empty string is the good case and anything else is shown
                // verbatim -- the reason is written for the operator.
                Toast.makeText(
                    this,
                    if (problem.isNullOrEmpty()) "Radio set: $preset" else problem,
                    Toast.LENGTH_LONG
                ).show()
                handler.removeCallbacks(refresh)
                handler.post(refresh)
            }
        }
    }

    // logLine now lives in buildSettingsControls(), rangeLine/surveyLine in
    // buildRadioTestControls() -- each next to the controls that write into
    // it, rather than a shared section gathering all three. Built once and
    // updated in place, unlike everything in localBox, which is torn down
    // and rebuilt on every 2 s refresh -- a button living there would be
    // replaced thirty times a minute, and a tap that landed mid-rebuild
    // would go nowhere.

    /**
     * A survey takes the radio off the operating frequency for minutes, so the
     * button says so and the line underneath stays visible for the duration.
     * Being off air without noticing is the failure this guards against --
     * every symptom of it looks like a dead radio or a dead peer.
     */
    private fun toggleSurvey() {
        executor.execute {
            val running = JSONObject(callPython("sweep_status") ?: "{}")
                .optBoolean("running")
            val reply = if (running) callPython("stop_sweep")
                        else callPython("start_sweep")
            handler.post {
                Toast.makeText(this, reply ?: "Survey unavailable", Toast.LENGTH_LONG).show()
            }
        }
    }

    /**
     * Records a CSV row per frame heard, carrying both ends' positions and the
     * signal stats, so a walk can be plotted rather than read. Modelled on
     * Meshtastic's Range Test module -- except the sender already exists, since
     * the mesh beacon is a numbered packet on a fixed interval, which is what
     * a range test transmitter is.
     */
    private fun toggleRangeTest() {
        executor.execute {
            val running = JSONObject(callPython("range_test_status") ?: "{}")
                .optBoolean("running")
            val reply = if (running) callPython("stop_range_test")
                        else callPython("start_range_test")
            // Stopping saves the CSV to Downloads straight away -- it is what
            // every stopped test was followed by, and it cannot be forgotten.
            val saved = if (running) LogRecorder.exportRangeTest(applicationContext) else null
            handler.post {
                Toast.makeText(
                    this,
                    if (running) "Range test stopped — $reply. " +
                        (saved?.let { "Saved to $it" } ?: "Nothing to save")
                    else if (reply.isNullOrEmpty()) "Could not start the range test"
                    else "Recording to $reply",
                    Toast.LENGTH_LONG
                ).show()
                handler.removeCallbacks(refresh)
                handler.post(refresh)
            }
        }
    }

    private fun renderRangeTest(status: JSONObject?) {
        val running = status?.optBoolean("running") ?: false
        rangeButton.text = if (running) "Stop range test" else "Range test"
        if (!running) {
            rangeLine.visibility = View.GONE
            return
        }
        val rows = status?.optInt("rows") ?: 0
        val noFix = status?.optInt("no_fix") ?: 0
        // The no-fix count is shown because it is the failure that looks like
        // success: rows accumulate, the file grows, and every one of them is
        // missing the distance the whole test exists to measure.
        rangeLine.text = "range test %s  ·  %d row%s%s".format(
            status?.optString("file") ?: "", rows, if (rows == 1) "" else "s",
            if (noFix > 0) "  ·  $noFix with no fix" else "")
        rangeLine.setTextColor(if (noFix > 0 && noFix == rows) COLOR_DOWN else COLOR_IDLE)
        rangeLine.visibility = View.VISIBLE
    }

    private fun renderSurvey(status: JSONObject?) {
        val running = status?.optBoolean("running") ?: false
        surveyButton.text = if (running) "Stop survey" else "Survey"

        val progress = status?.optJSONObject("progress")
        val result = status?.optJSONArray("result")

        val text = when {
            running && progress != null ->
                "OFF AIR — surveying %.3f MHz (%d/%d)".format(
                    progress.optLong("freq_hz") / 1_000_000.0,
                    progress.optInt("done"), progress.optInt("total"))
            running -> "OFF AIR — survey starting"
            result != null && result.length() > 0 ->
                (0 until result.length()).joinToString("\n") { result.optString(it) }
            else -> ""
        }
        surveyLine.text = text
        surveyLine.setTextColor(if (running) COLOR_DOWN else COLOR_IDLE)
        surveyLine.visibility = if (text.isEmpty()) View.GONE else View.VISIBLE
    }

    /**
     * Export runs off the UI thread: it copies the whole run, which at the
     * 16 MiB cap is far too much to do on the main looper.
     */
    private fun exportLog() {
        Toast.makeText(this, "Exporting…", Toast.LENGTH_SHORT).show()
        executor.execute {
            val where = LogRecorder.export(applicationContext)
            handler.post {
                Toast.makeText(
                    this,
                    where?.let { "Saved to $it" } ?: "Nothing to export",
                    Toast.LENGTH_LONG
                ).show()
            }
        }
    }

    /**
     * Copies the newest range test CSV to Downloads. Safe mid-test: every row
     * is flushed as it is written, so the copy holds everything heard so far.
     */

    /**
     * Red when it is off, because a test with no log is otherwise discovered
     * hours later, back at a laptop, by which point the ring buffer has
     * discarded the answer -- which is exactly how the 2026-08-14 range test
     * lost its record. The size ticking upward is what proves it is actually
     * recording rather than merely having been asked to.
     */
    private fun renderLog() {
        val recording = LogRecorder.isRecording()
        val file = LogRecorder.currentLogFile()
        logToggle.text = if (recording) "Stop log" else "Start log"
        logLine.text = when {
            recording && file != null ->
                "log ${file.name}  ·  ${formatBytes(LogRecorder.currentSizeBytes())}"
            file != null -> "log stopped  ·  ${formatBytes(LogRecorder.currentSizeBytes())}"
            else -> "Log NOT being recorded"
        }
        logLine.setTextColor(if (recording) COLOR_IDLE else COLOR_DOWN)
    }

    private fun applyPassphrase(passphrase: String) {
        executor.execute {
            val fingerprint = callPython("set_mesh_passphrase", passphrase)
            handler.post {
                if (fingerprint.isNullOrEmpty()) {
                    Toast.makeText(this, "Could not set the passphrase", Toast.LENGTH_LONG).show()
                } else {
                    Toast.makeText(this, "Network key is now $fingerprint", Toast.LENGTH_LONG).show()
                }
                // The peer list was cleared by the re-key, so pull a fresh one
                // rather than leaving the old network on screen for 2 seconds.
                // removeCallbacks first: `refresh` reschedules itself, so
                // posting it again without cancelling would leave two chains
                // running and permanently double the poll rate.
                handler.removeCallbacks(refresh)
                handler.post(refresh)
            }
        }
    }

    private fun callPython(method: String, vararg args: String): String? =
        PythonRnsService.call(method, *args)

    /** Durations offered for the Advanced tab's auto-erase timers. */
    private val eraseDurations = listOf(
        3600 to "1 hour", 6 * 3600 to "6 hours", 12 * 3600 to "12 hours",
        24 * 3600 to "1 day", 2 * 24 * 3600 to "2 days",
        7 * 24 * 3600 to "7 days", 30 * 24 * 3600 to "30 days")

    private fun eraseDurationLabel(seconds: Int): String {
        if (seconds <= 0) return "off"
        val day = 24 * 3600
        val hour = 3600
        return when {
            seconds % day == 0 -> "${seconds / day} day${if (seconds / day == 1) "" else "s"}"
            seconds % hour == 0 -> "${seconds / hour} hour${if (seconds / hour == 1) "" else "s"}"
            else -> "$seconds seconds"
        }
    }

    /** "5d 3h", "2h 41m", "3m 12s", "9s" -- time remaining, not a duration. */
    private fun countdown(seconds: Int): String {
        val d = seconds / 86400
        val h = (seconds % 86400) / 3600
        val m = (seconds % 3600) / 60
        val s = seconds % 60
        return when {
            d > 0 -> "${d}d ${h}h"
            h > 0 -> "${h}h ${m}m"
            m > 0 -> "${m}m ${s}s"
            else -> "${s}s"
        }
    }

    private fun pickDuration(onPick: (Int) -> Unit) {
        MaterialAlertDialogBuilder(this)
            .setTitle("Erase after")
            .setItems(eraseDurations.map { it.second }.toTypedArray()) { _, i ->
                onPick(eraseDurations[i].first)
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    /**
     * A plain 800 Hz tone (the modem's own first_tone, so it's testing the
     * same frequency the K1 PRO's threshold circuit has to react to) at full
     * digital and stream volume, held for 10s. No codec2 involved -- this
     * isolates the audio path itself from the modem, so a dial that won't
     * hold steady here is a hardware/level problem no amount of burst-side
     * tuning will fix.
     */
    private fun runTestTone() {
        Toast.makeText(this, "Playing 10s test tone at 800 Hz, full volume...",
            Toast.LENGTH_SHORT).show()
        executor.execute {
            try {
                val sampleRate = 8000
                val freqHz = 800.0
                val durationS = 10.0
                val n = (sampleRate * durationS).toInt()
                val pcm = ByteArray(n * 2)
                for (i in 0 until n) {
                    val sample = (32767.0 * Math.sin(2.0 * Math.PI * freqHz * i / sampleRate))
                        .toInt().coerceIn(-32768, 32767)
                    pcm[i * 2] = (sample and 0xFF).toByte()
                    pcm[i * 2 + 1] = ((sample shr 8) and 0xFF).toByte()
                }

                val audioManager = getSystemService(AUDIO_SERVICE) as AudioManager
                val usbOut = audioManager.getDevices(AudioManager.GET_DEVICES_OUTPUTS)
                    .firstOrNull {
                        it.type == AudioDeviceInfo.TYPE_USB_HEADSET
                                || it.type == AudioDeviceInfo.TYPE_USB_DEVICE
                    }

                val minBuf = AudioTrack.getMinBufferSize(
                    sampleRate, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT)
                val track = AudioTrack.Builder()
                    .setAudioAttributes(
                        AudioAttributes.Builder()
                            .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                            .build())
                    .setAudioFormat(
                        AudioFormat.Builder()
                            .setSampleRate(sampleRate)
                            .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                            .build())
                    .setBufferSizeInBytes(maxOf(minBuf, pcm.size))
                    .setTransferMode(AudioTrack.MODE_STATIC)
                    .build()

                if (usbOut != null) {
                    track.preferredDevice = usbOut
                }
                track.setVolume(1.0f)
                audioManager.setStreamVolume(
                    AudioManager.STREAM_VOICE_CALL,
                    audioManager.getStreamMaxVolume(AudioManager.STREAM_VOICE_CALL), 0)

                track.write(pcm, 0, pcm.size)
                track.play()
                Thread.sleep((durationS * 1000).toLong() + 300)
                track.stop()
                track.release()

                handler.post {
                    Toast.makeText(this, "Test tone finished", Toast.LENGTH_SHORT).show()
                }
            } catch (e: Exception) {
                Log.e(TAG, "Test tone failed", e)
                handler.post {
                    Toast.makeText(this, "FAIL: ${e.message}", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    /**
     * RX half of the beacon-code probe. The window is derived from
     * fm_beacon_probe.expected_burst_s() -- the SAME real CODENAME/RS/
     * REPEATS/LEAD_IN_S numbers the TX side actually builds against --
     * rather than a hand-maintained constant, which already went stale
     * once (found 2026-09-20: a fixed 12s window, sized for an older
     * ~7.4s burst, left under 1.1s of margin once REPEATS/RS changed and
     * the real burst grew to ~11s -- not nearly enough for feed()'s own
     * need for roughly another burst-length of trailing audio to flush
     * its last frame, on top of ordinary tap-timing slack). Window =
     * burst duration, doubled (burst itself + a full burst-length of
     * flush tail), plus a fixed lead-in allowance for the gap between
     * tapping this button and tapping TX on the other end.
     */
    private val beaconProbeRxLeadS = 3.0

    /**
     * Writes a small text result to Downloads under a unique, timestamped
     * name -- same MediaStore-on-API-29+/app-files-dir-below-it pattern as
     * LogRecorder.export, and readable off the phone the same two ways
     * (Files app / share target, or `adb pull` with no `run-as` needed).
     * Timestamped rather than a fixed name so a batch script's `ls -t` on
     * Downloads always finds the trial it just ran without the two of them
     * ever colliding on one filename.
     */
    private fun saveTextToDownloads(name: String, text: String): String? =
        saveBytesToDownloads(name, "text/plain", text.toByteArray())

    private fun saveBytesToDownloads(name: String, mime: String, data: ByteArray): String? {
        return try {
            val out = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                val values = ContentValues().apply {
                    put(MediaStore.MediaColumns.DISPLAY_NAME, name)
                    put(MediaStore.MediaColumns.MIME_TYPE, mime)
                    put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS)
                }
                val uri = contentResolver
                    .insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) ?: return null
                contentResolver.openOutputStream(uri) to "Downloads/$name"
            } else {
                val dir = File(getExternalFilesDir(null), "exports")
                dir.mkdirs()
                val file = File(dir, name)
                file.outputStream() to file.absolutePath
            }
            val (stream, where) = out
            (stream ?: return null).use { it.write(data) }
            where
        } catch (e: Exception) {
            Log.e(TAG, "could not save $name to Downloads", e)
            null
        }
    }

    private fun fetchStatus(): String? = try {
        if (Python.isStarted()) {
            Python.getInstance().getModule("rns_bridge").callAttr("get_status").toString()
        } else {
            null
        }
    } catch (e: Exception) {
        // Expected briefly at startup, before rns_bridge has finished importing.
        Log.d(TAG, "status unavailable", e)
        null
    }

    private fun render(json: String?) {
        localBox.removeAllViews()
        peerBox.removeAllViews()
        messageBox.removeAllViews()

        // Before the early returns below: whether the log is recording is
        // independent of whether the bridge is up, and matters most when it
        // is not. Same for which wire the radio is on -- that line is at its
        // most useful on a screen that is otherwise reporting nothing.
        renderLog()
        if (::audioBench.isInitialized) audioBench.visibility =
            if (RadioLink.fmInUse(this)) View.VISIBLE else View.GONE
        if (::rxMeter.isInitialized) rxMeter.visibility =
            if (RadioLink.fmInUse(this)) View.VISIBLE else View.GONE

        if (json == null) {
            localBox.addView(line("Starting bridge…", COLOR_IDLE))
            addRadioLinkFallback()
            hideSections()
            return
        }

        val status = try {
            JSONObject(json)
        } catch (e: Exception) {
            localBox.addView(line("Bad status payload: ${e.message}", COLOR_DOWN))
            addRadioLinkFallback()
            hideSections()
            return
        }

        if (!status.optBoolean("ok", false)) {
            localBox.addView(line("Bridge error: ${status.optString("error")}", COLOR_DOWN))
            addRadioLinkFallback()
            hideSections()
            return
        }

        peerHeading.visibility = View.VISIBLE

        val nodeId = status.optString("node_id")
        val name = status.optString("name")
        val callsign = status.optString("callsign")
        localBox.addView(TextView(this).apply {
            // Device name leads. The callsign is appended only when ATAK has
            // supplied one -- it must never be the thing you rely on to know
            // which node this is.
            // The name teammates see: the name, then the id (node_names.py).
            val shown = status.optString("label").ifEmpty {
                if (name.isEmpty()) nodeId else name
            }
            text = "This node: " + shown +
                    (if (callsign.isEmpty()) "" else "  [$callsign]")
            textSize = 16f
            setTypeface(typeface, Typeface.BOLD)
            setPadding(0, 0, 0, dp(2))
        })
        localBox.addView(line("id $nodeId", COLOR_IDLE))
        localBox.addView(Ui.textButton(this, "Rename this phone").apply {
            setOnClickListener { showRenameDialog(nodeId) }
        })

        // Which radio this phone is actually using. Only worth a line over
        // Bluetooth: down a cable the answer is visible from across the room,
        // but two radios in a bag and two phones in two pockets is a pairing
        // nothing else on either screen states. "Identify" on the radio link
        // screen makes the box itself say which one it is.
        if (RadioLink.isBluetooth(this)) {
            localBox.addView(line("radio ${RadioLink.radioName(this)}, over Bluetooth", COLOR_IDLE))
        }
        // The same for firmware: an RNode and a Meshtastic board look identical
        // on a desk and behave very differently (a settings page that works on
        // one is refused by the other), and nothing else here says which is
        // plugged in.
        if (RadioLink.isMeshtastic(this)) {
            val wire = if (RadioLink.isBluetooth(this)) "Bluetooth" else "USB"
            localBox.addView(line("radio is a Meshtastic board, over $wire", COLOR_IDLE))
            // Settings that stop the board behaving like the radio the app is
            // built around, in plain words (see mt_config.warnings). Shown here
            // because each one looks like a dead or noisy radio and nothing else
            // on this screen would explain it.
            val board = status.optJSONObject("board")
            val warnings = board?.optJSONArray("warnings")
            if (warnings != null) {
                for (i in 0 until warnings.length()) {
                    localBox.addView(line(warnings.optString(i), COLOR_WARN))
                }
            }
            // The board compared with the APP's own settings -- preset,
            // frequency, power, the channel derived from the passphrase. A
            // difference is how two phones with one passphrase end up on boards
            // that cannot hear each other, so it is said here, with the remedy.
            val differs = board?.optJSONArray("profile_changes")?.length() ?: 0
            if (differs > 0) {
                localBox.addView(line(
                    "The board is not on this app's settings ($differs " +
                        (if (differs == 1) "difference" else "differences") +
                        ") - Network settings → Meshtastic board → Use the app's settings",
                    COLOR_WARN
                ))
            }
        }

        // Read off both phones and compare, the same way the key fingerprint
        // is used. A protocol gap makes two nodes ignore each other while both
        // look perfectly healthy, and the build stamp catches the case before
        // that one: only one phone got the new APK.
        // Informational lines (build stamp, FM net code and operating point,
        // receive summary, re-send counts) only with Advanced → Advanced
        // features → Show detailed status. Warnings always show.
        val details = RadioLink.statusDetails(this)
        val protocol = status.optInt("protocol", 0)
        if (details) localBox.addView(line(
            "protocol v$protocol   ·   build ${BuildConfig.BUILD_STAMP}",
            COLOR_IDLE
        ))

        // Present only when an FM interface is actually BUILT -- FM-only mode
        // or LoRa-primary with FM backup. Its absence is what keeps every
        // LoRa-only node's screen exactly as it was: there is no audio path
        // there to report "no audio" about.
        val fm = status.optJSONObject("fm")
        val fmHealth = fm?.optJSONObject("health")

        val rnodeUp = status.optBoolean("rnode_online")
        val atakUp = status.optBoolean("atak_connected")
        val peerCount = status.optJSONArray("peers")?.length() ?: 0
        val reliable = status.optJSONObject("reliable")
        val waiting = reliable?.optJSONArray("inflight")?.length() ?: 0
        val failed = reliable?.optJSONArray("undelivered")?.length() ?: 0

        // Three words, in the order you would ask them: is the radio alive, is
        // ATAK attached, is anybody out there. Everything below is detail.
        val strip = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(8), 0, dp(10))
        }
        // A LINK THAT REPORTS online=true FOR ITS WHOLE LIFE CANNOT DRIVE
        // THIS PILL. FmInterface is such a link -- it is online from
        // construction, so "Radio ok" would show with the cable unplugged and
        // the radio off. What the receive path has actually OBSERVED is the
        // honest substitute; see fm_health.py for why it is graded rather than
        // binary. Two of the gradings are the point: "No traffic" is a WARNING
        // and not a fault, because an idle link and a broken one look
        // identical from here and claiming either would be a guess, while
        // "Garbled" IS a fault -- the link is provably carrying signal and
        // provably delivering none of it.
        // The first pill is the radio CARRYING traffic (operator, 2026-11-10):
        // it used to show FM's receive state whenever FM backup was on, so a
        // healthy LoRa node with no FM cable plugged in led with a red "No
        // audio". FM's state now rides on the FM link button below.
        val activeNow = status.optJSONObject("link")?.optString("active_link")
            ?: if (RadioLink.isFm(this)) "fm" else "lora"
        if (fmHealth != null && activeNow == "fm") {
            val fmState = fmHealth.optString("state")
            strip.addView(pill(
                when (fmState) {
                    "hearing" -> "Hearing"
                    // Decoding, but nothing usable came out of it -- see
                    // fm_health.py's GARBLED. Named for the symptom the
                    // operator can act on, not the mechanism.
                    "garbled" -> "Garbled"
                    "quiet" -> "No traffic"
                    "deaf" -> "Silent"
                    "down" -> "No audio"
                    else -> "Audio ?"
                },
                when (fmState) {
                    "hearing" -> STATE_UP
                    "quiet" -> STATE_WARN
                    "garbled" -> STATE_DOWN
                    else -> STATE_DOWN
                }))
        } else {
            strip.addView(pill(
                if (rnodeUp) "Radio ok" else "No radio",
                if (rnodeUp) STATE_UP else STATE_DOWN))
        }
        strip.addView(pill(
            if (atakUp) "ATAK ok" else "No ATAK",
            if (atakUp) STATE_UP else STATE_DOWN))
        // A mesh of nobody is not a fault -- it is what a node alone looks
        // like -- so it warns rather than alarms.
        strip.addView(pill(
            if (peerCount == 0) "No peers" else "Mesh $peerCount",
            if (peerCount == 0) STATE_WARN else STATE_UP))
        localBox.addView(strip)

        // The one-line verdict, and a fix card when something is wrong, above
        // everything else on this screen. It reads the same status the pills
        // and lines below do; it does not replace them yet.
        localBox.addView(
            buildVerdictCard(status, rnodeUp, atakUp, peerCount, activeNow,
                fmHealth?.optString("state")), 0)

        // THE TRANSMIT COUNTER, in words. The node is online and receiving when
        // its nonce budget runs out, so nothing else on this screen looks wrong
        // while it reaches nobody -- the same trap as FM TEST MODE below, and
        // shown for every link, which is why it sits outside the FM block.
        // Stopped is a fault (COLOR_DOWN, the strongest colour this file has);
        // the early warning and the node-id notice are warnings.
        // The reason arrives as a whole status line that already starts with
        // "TRANSMIT STOPPED: "; keep only the cause so the banner is not doubled.
        val txStopped = status.optString("tx_stopped").removePrefix("TRANSMIT STOPPED: ")
        val txUsed = status.optInt("tx_counter_used", 0)
        if (txStopped.isNotEmpty()) {
            localBox.addView(line(
                "TRANSMITTING STOPPED: $txStopped. Set a NEW passphrase in " +
                    "Network settings (every phone needs it).",
                COLOR_DOWN))
        } else if (txUsed >= status.optInt("tx_counter_warn_at", Int.MAX_VALUE)) {
            val txLimit = status.optInt("tx_counter_limit", 0)
            localBox.addView(line(
                "Change the passphrase soon: transmit counter $txUsed of $txLimit " +
                    "used. The app stops transmitting at $txLimit.",
                COLOR_WARN))
        }
        if (status.optBoolean("node_id_changed")) {
            localBox.addView(line(
                "This phone has a new node id (its counter file was lost). " +
                    "Other phones will see it as a new node.",
                COLOR_WARN))
        }

        // The auto-erase countdown, always shown: a wipe is the one event that
        // must never surprise the operator, so it sits outside the `details`
        // gate and outside the FM block. Off timers report nothing.
        val wipe = status.optJSONObject("wipe")
        val wipeDeadman = wipe?.optInt("deadman_in_s", -1) ?: -1
        val wipeSilence = wipe?.optInt("silence_in_s", -1) ?: -1
        if (wipeDeadman >= 0) {
            localBox.addView(line(
                "Erases all settings in " + countdown(wipeDeadman) + ". " +
                    "Advanced tab → Auto-erase to change or cancel.",
                COLOR_WARN))
        }
        if (wipeSilence >= 0) {
            localBox.addView(line(
                "Erases all settings in " + countdown(wipeSilence) +
                    " if no peer is heard before then.",
                COLOR_WARN))
        }

        // THE FM LINK'S OWN HONESTY BLOCK: four things no other link has to
        // say, all of them consequences of there being no acknowledgements on
        // this one (see fm_resend.py). Each existed for a measured reason, so
        // each is commented where it is rendered rather than as a list here.
        if (fm != null) {
            // 1. WHAT THIS LINK IS RUNNING, first in the block, because the
            //    tone placement is the one FM setting whose mismatch produces
            //    no symptom but silence -- on both ends, with nothing in
            //    either log to say so. Two operators comparing this line is
            //    still the only check that exists.
            //
            //    Tinted as a warning when the placement is not the measured
            //    default: a non-standard one is not an error, but it IS
            //    something worth noticing before concluding the radios are at
            //    fault.
            // The net code first: the short line two operators read to each
            // other. Equal codes are on the same net whatever each node's
            // profile is called (fm_custom.net_code).
            fm.optString("net_code").takeIf { details && it.isNotEmpty() }?.let {
                localBox.addView(line("FM net code: $it (must match the other radios)",
                    if (fm.optBoolean("profile_is_default", true)) COLOR_IDLE
                    else COLOR_WARN))
            }
            fm.optString("operating_point").takeIf { details && it.isNotEmpty() }?.let {
                localBox.addView(line(it,
                    if (fm.optBoolean("profile_is_default", true)) COLOR_IDLE
                    else COLOR_WARN))
            }
            // What that placement has actually been MEASURED on, which for a
            // handheld operator running the desktop-measured default is the
            // one honest thing this screen can tell them. New in the rebuild
            // -- Phase 1 made every profile carry its own evidence precisely
            // so this line could exist.
            fm.optString("evidence").takeIf { details && it.isNotEmpty() }?.let {
                localBox.addView(line(it, COLOR_IDLE))
            }
            // A burst going out UNKEYED although the configuration asks for
            // CM108. Read from the audio service rather than from Python,
            // because it is a fact about the cable attached to this phone --
            // see FmAudioBridgeService.keylessReason, which also has the
            // measurement for why this is marginal rather than fatal.
            // TEST MODE, read live from the preference rather than from Python:
            // the node is online and receiving, so nothing else on this screen
            // looks wrong, and it reaches nobody. See RadioLink.fmTxOff.
            if (RadioLink.fmTxOff(this)) {
                localBox.addView(line(
                    "FM TEST MODE: this node is NOT transmitting. It hears " +
                        "traffic but sends no beacons, messages or resends, so " +
                        "other nodes will lose it. Turn it off in Radio link " +
                        "(Advanced tab → Show advanced features) when the test is done.",
                    COLOR_WARN))
            }
            FmAudioBridgeService.keylessReason?.let {
                localBox.addView(line(
                    "FM is transmitting WITHOUT PTT ($it). The lead-in is " +
                        "sized for keyed transmission, so VOX will clip the " +
                        "front of every burst -- plug in a CM108 cable or " +
                        "expect marginal delivery.",
                    COLOR_WARN))
            }
            // 2. THE RECEIVE READING IN WORDS, because the states it
            //    distinguishes are the ones an operator can act on: "Silent"
            //    means check the radio, "No audio" means the app is broken.
            //    Tinted on saturation, which is the one measured, directly
            //    fixable condition here whose symptom otherwise reads as
            //    healthy.
            fmHealth?.optString("summary")?.takeIf {
                it.isNotEmpty() && (details || fmHealth.optBoolean("saturated"))
            }?.let {
                localBox.addView(line(it,
                    if (fmHealth.optBoolean("saturated")) COLOR_WARN else COLOR_IDLE))
            }
            // 3. THE RECEIVE LEVEL as a live number, with the target band and
            //    which way to turn the knob -- see fm_health.level_line(). The
            //    saturation warning above says only that the level is wrong in
            //    one direction; this says where it actually is, so correcting
            //    it cannot silently overshoot into "Silent", which is exactly
            //    what happened twice on 2026-09-30.
            // Shown without details when it is advice: which way to turn the
            // volume knob.
            fmHealth?.optString("level_line")?.takeIf {
                it.isNotEmpty() && (details ||
                    fmHealth.optString("level_state") !in setOf("good", "none"))
            }?.let {
                localBox.addView(line(it, when (fmHealth.optString("level_state")) {
                    "good" -> COLOR_UP
                    "none" -> COLOR_IDLE
                    else -> COLOR_WARN
                }))
            }
            // 4. THAT DELIVERY IS NOT CONFIRMABLE AT ALL, stated plainly
            //    rather than implied by the absence of an error.
            val inflight = fm.optJSONObject("resend")
                ?.optJSONArray("inflight")?.length() ?: 0
            val confirmed = fm.optInt("confirmed_total", 0)
            if (inflight > 0) {
                localBox.addView(line(
                    "$inflight message(s) still being re-sent -- confirmed " +
                        "only if a peer happens to report hearing them",
                    COLOR_WARN))
            } else if (details) {
                localBox.addView(line(
                    "nothing waiting to be re-sent", COLOR_IDLE))
            }
            // Worth stating separately from the count above: a confirmation
            // here is a peer volunteering that it heard something, on its own
            // beacon schedule. The absence of one means nothing at all, which
            // is the opposite of how a delivery indicator usually reads.
            if (details && confirmed > 0) {
                localBox.addView(line(
                    "$confirmed message(s) confirmed heard by a peer",
                    COLOR_IDLE))
            }
        }

        // Which links exist and which one is carrying traffic, as a row of
        // buttons: the active link filled, a link standing by as backup
        // outlined, one that is not set up dimmed. Tapping any opens Radio
        // link. The force buttons moved to the Advanced tab (Advanced features),
        // so a forced link is spelled out here: it is the one setting that
        // can strand a node on a dead link with nothing else looking wrong.
        // The "link" block from get_status() exists only once two links are
        // BUILT; without it the one link there is is the active one.
        val linkBlock = status.optJSONObject("link")
        val fmBuilt = status.optJSONObject("fm") != null
        val loraBuilt = !RadioLink.isFm(this)
        val wifiBuilt = linkBlock?.optJSONObject("wifi_health") != null
        val activeLink = linkBlock?.optString("active_link")
            ?: if (loraBuilt) "lora" else "fm"
        val override = linkBlock?.optString("link_override", "auto") ?: "auto"
        val chips = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, 0, 0, dp(4))
        }
        localBox.addView(line("Links · tap to change" +
                if (RadioLink.pendingRestart(this)) "  ·  restart to apply" else "",
            if (RadioLink.pendingRestart(this)) COLOR_WARN else COLOR_IDLE))
        // FM's receive state, in a word, on the FM button itself.
        val fmWord = when (fm?.optJSONObject("health")?.optString("state")) {
            "hearing" -> "hearing"
            "garbled" -> "garbled"
            "quiet" -> null
            "deaf" -> "silent"
            "down" -> "no audio"
            else -> null
        }
        fun chip(name: String, link: String, built: Boolean) {
            val active = built && link == activeLink
            val state = when {
                active -> "active"
                built -> "backup"
                else -> "off"
            }
            val extra = if (link == "fm" && built && fmWord != null) " · $fmWord" else ""
            val b = if (active) Ui.filled(this, "$name · $state$extra")
                    else Ui.outlined(this, "$name · $state$extra")
            b.apply {
                textSize = 12f
                maxLines = 2
                minWidth = 0
                minimumWidth = 0
                setPadding(dp(4), paddingTop, dp(4), paddingBottom)
                alpha = if (built) 1f else 0.45f
                layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
                    .apply { marginEnd = dp(4) }
                setOnClickListener { showRadioLinkDialog() }
            }
            chips.addView(b)
        }
        chip("LoRa", "lora", loraBuilt)
        chip("FM", "fm", fmBuilt)
        // WiFi is an advanced link: its button only appears once it is on, or
        // once advanced features are.
        if (wifiBuilt || RadioLink.advancedEnabled(this)) chip("WiFi", "wifi", wifiBuilt)
        localBox.addView(chips)
        if (linkBlock != null && override != "auto") {
            localBox.addView(line(
                "Link forced to " + linkName(override) + ": automatic failover is off. Advanced tab → Advanced " +
                    "features → Auto turns it back on.",
                COLOR_WARN))
        }
        renderOverrideButtons(override, linkBlock != null)

        val duty = status.optDouble("duty_pct", 0.0)
        val load = status.optDouble("channel_load_pct", -1.0)
        localBox.addView(tileRow(
            tile("Airtime", "%.1f%%".format(duty), levelFor(duty, AIRTIME_WARN, AIRTIME_BAD)),
            tile("Channel",
                if (load < 0) "—" else "%.0f%%".format(load),
                if (load < 0) STATE_UP else levelFor(load, AIRTIME_WARN, AIRTIME_BAD))
        ))
        localBox.addView(tileRow(
            // Red here means the node is suppressing its own retries: this is
            // DEFAULT_CONGESTION_INFLIGHT, so the screen and reliable.py agree
            // on what "struggling" means.
            tile("Waiting", waiting.toString(),
                when {
                    waiting > WAITING_BAD -> STATE_DOWN
                    waiting >= WAITING_WARN -> STATE_WARN
                    else -> STATE_UP
                }),
            tile("Undelivered", failed.toString(),
                if (failed > 0) STATE_DOWN else STATE_UP)
        ))

        // Conditions on the channel rather than this node's own behaviour --
        // the number that says whether a weak signal is weak because the other
        // node is far away or because this end is sitting in noise. Absent
        // until the radio has reported its first stats frame.
        // Above the channel conditions: what the radio is SET to has to be
        // readable next to what it is HEARING, and the setting is the one you
        // compare against the other phone.
        // The full radio line only with detailed status: its preset and
        // frequency, the parts to compare, are on the key line below.
        val radioLine = status.optString("radio")
        if (details && radioLine.isNotEmpty()) localBox.addView(line(radioLine, COLOR_IDLE))

        // Demoted, not deleted. The channel line and the tx-policy counters are
        // the two most useful things on this screen when something is wrong and
        // the two least useful the rest of the time -- and the policy line is
        // raw log output, which is not something to read first while standing
        // outside. Folded behind a tap; the numbers that matter are tiles now.
        val channel = status.optString("channel")
        val policy = status.optString("policy")
        val detail = listOf(channel, policy).filter { it.isNotEmpty() }
        if (details && detail.isNotEmpty()) {
            val body = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                visibility = if (diagnosticsOpen) View.VISIBLE else View.GONE
            }
            detail.forEach { body.addView(line(it, COLOR_IDLE)) }
            localBox.addView(TextView(this).apply {
                text = if (diagnosticsOpen) "Diagnostics ⌄" else "Diagnostics ›"
                textSize = 13f
                setTextColor(COLOR_HEADING)
                setPadding(0, dp(8), 0, dp(4))
                setOnClickListener {
                    diagnosticsOpen = !diagnosticsOpen
                    body.visibility = if (diagnosticsOpen) View.VISIBLE else View.GONE
                    text = if (diagnosticsOpen) "Diagnostics ⌄" else "Diagnostics ›"
                }
            })
            localBox.addView(body)
        }

        renderKey(status)

        renderMessages(status.optJSONObject("reliable"))

        val peers = status.optJSONArray("peers")
        if (peers == null || peers.length() == 0) {
            peerBox.addView(line("No peers heard yet.", COLOR_IDLE))
            return
        }
        for (i in 0 until peers.length()) {
            peerBox.addView(peerRow(peers.getJSONObject(i)))
        }
    }

    /**
     * "Network key 3f9a · 12 heard" — the two facts that answer "why is the
     * other phone not showing up".
     *
     * The warning keys off `since_accept`, the run of rejections with nothing
     * decrypting in between, and NOT off the cumulative rejected count. The
     * 2026-08-04 bench proved why: when one phone re-keyed, the *other* one
     * had 33 successful frames behind it and 2 rejections in front, so any
     * rule comparing totals stayed quiet on the device that had just been cut
     * off — the one whose user most needed telling. `since_accept` returns to
     * zero the moment anything decrypts, so it describes now, not history.
     */
    private fun renderKey(status: JSONObject) {
        val key = status.optString("key")
        val meshStats = status.optJSONObject("mesh")
        val rejected = meshStats?.optInt("unauthenticated", 0) ?: 0
        val accepted = meshStats?.optInt("unwrapped", 0) ?: 0
        val sinceAccept = meshStats?.optInt("since_accept", 0) ?: 0

        if (!status.optBoolean("encrypted", false)) {
            keyLine.text = "Network key: not set up yet"
            keyLine.setTextColor(COLOR_IDLE)
            return
        }
        // Checked before the passphrase warning: both can be true at once, but
        // only one names the actual fix, and updating one phone before the
        // other is a far more likely way to arrive here than a typo.
        val wrongVersion = meshStats?.optInt("wrong_version", 0) ?: 0
        if (wrongVersion > 0) {
            val peer = meshStats?.optInt("peer_version", 0) ?: 0
            val mine = meshStats?.optInt("version", 0) ?: 0
            val peerFormat = meshStats?.optInt("peer_frame_format", 0) ?: 0
            val myFormat = meshStats?.optInt("frame_format", 0) ?: 0
            keyLine.text = if (peerFormat > 0) {
                // Same protocol version, older radio envelope: the version
                // numbers alone would read "v15, this one is v15".
                "Another node uses radio frame format $peerFormat, this one uses $myFormat — update it"
            } else {
                "Another node is on protocol v$peer, this one is v$mine — update it"
            }
            keyLine.setTextColor(COLOR_DOWN)
            return
        }

        val mismatch = sinceAccept >= MISMATCH_FRAMES
        // What must match on every phone, on one line: the key, then the
        // preset and frequency (the first two parts of the radio line).
        val radioShort = status.optString("radio").split("·")
            .map { it.trim() }.filter { it.isNotEmpty() }.take(2).joinToString(" · ")
        val detail = StringBuilder("Network key $key")
        if (radioShort.isNotEmpty()) detail.append("  ·  $radioShort")
        if (mismatch) {
            // Names the likely cause rather than reporting a number, because
            // "2 rejected" reads as trivia and "check the passphrase" is the
            // actual next step.
            detail.append("  ·  nothing decrypting — check the passphrase")
        } else {
            if (accepted > 0) detail.append("  ·  $accepted heard")
            if (rejected > 0) detail.append("  ·  $rejected rejected")
        }
        keyLine.text = detail.toString()
        keyLine.setTextColor(if (mismatch) COLOR_DOWN else COLOR_IDLE)
    }

    /** While the bridge is not reporting there are no link buttons to tap,
     *  and a wrong radio link is a common reason it is not -- so the dialog
     *  stays one tap away. It is built from Android's own state, so it opens
     *  with the bridge down. */
    private fun addRadioLinkFallback() {
        localBox.addView(Ui.outlined(this, "Radio link: " + RadioLink.label(this) +
                if (RadioLink.pendingRestart(this)) "  (restart to apply)" else "").apply {
            setOnClickListener { showRadioLinkDialog() }
        })
    }

    private fun hideSections() {
        peerHeading.visibility = View.GONE
        messageHeading.visibility = View.GONE
        messageBox.visibility = View.GONE
    }

    /**
     * One-shot traffic -- chat, drawings, routes -- awaiting acknowledgement,
     * and the ones that never got it.
     *
     * Position reports never appear here, and shouldn't: ATAK re-sends them
     * every few seconds, so a dropped one costs nothing. A dropped chat
     * message is gone for good, and before this section existed it looked
     * exactly like one that had arrived.
     */
    private fun renderMessages(reliable: JSONObject?) {
        val inflight = reliable?.optJSONArray("inflight")
        val undelivered = reliable?.optJSONArray("undelivered")
        val count = (inflight?.length() ?: 0) + (undelivered?.length() ?: 0)
        if (count == 0) {
            messageHeading.visibility = View.GONE
            messageBox.visibility = View.GONE
            return
        }
        messageHeading.visibility = View.VISIBLE
        messageBox.visibility = View.VISIBLE

        // Failures first. Something still in flight is not news; something
        // that never arrived is.
        if (undelivered != null) {
            for (i in 0 until undelivered.length()) {
                messageBox.addView(messageRow(undelivered.getJSONObject(i), false))
            }
        }
        if (inflight != null) {
            for (i in 0 until inflight.length()) {
                messageBox.addView(messageRow(inflight.getJSONObject(i), true))
            }
        }
    }

    private fun messageRow(msg: JSONObject, inFlight: Boolean): View {
        val peers = msg.optJSONArray(if (inFlight) "waiting_on" else "missing")
        val names = StringBuilder()
        for (i in 0 until (peers?.length() ?: 0)) {
            val peerName = peers!!.optString(i)
            if (peerName.isEmpty()) continue
            if (names.isNotEmpty()) names.append(", ")
            names.append(peerName)
        }
        val attempts = msg.optInt("attempts", 1)
        val age = msg.optDouble("age_s", 0.0)

        val row = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(6), 0, dp(6))
        }

        val header = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        header.addView(TextView(this).apply {
            text = if (inFlight) "◌" else "✕"
            setTextColor(if (inFlight) COLOR_IDLE else COLOR_DOWN)
            textSize = 16f
            setPadding(0, 0, dp(10), 0)
        })
        header.addView(TextView(this).apply {
            // Worded for what was observed: a message here has had NO answer
            // from anyone. One that a single node acknowledged leaves this
            // list as done, whoever else may still lack it (see the Python
            // log's "acknowledged by ... NOT confirmed for ..." line).
            text = if (inFlight) "Waiting for any node to acknowledge" else "Nobody acknowledged it"
            textSize = 15f
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(if (inFlight) Ui.onSurface(this@MainActivity) else COLOR_DOWN)
        })
        row.addView(header)

        // A message displaced by the in-flight cap was never given its retries,
        // so "no reply from" would blame a peer for a decision this node made.
        val reason = msg.optString("reason")
        val displaced = !inFlight && reason.isNotEmpty() && reason != "no acknowledgement"

        val detail = StringBuilder()
        when {
            displaced -> detail.append(reason)
            names.isEmpty() -> detail.append(if (inFlight) "no peers" else "no peer answered")
            else -> detail.append(if (inFlight) "waiting on " else "no reply from ").append(names)
        }
        detail.append("  ·  ").append(if (attempts == 1) "1 try" else "$attempts tries")
        detail.append("  ·  ").append(if (age < 1) "just now" else "%.0fs ago".format(age))
        row.addView(line(detail.toString(), COLOR_IDLE))
        row.addView(line(msg.optString("label"), COLOR_IDLE))
        return row
    }

    private fun peerRow(peer: JSONObject): View {
        val connected = peer.optBoolean("connected")
        val nodeId = peer.optString("node_id")
        val name = peer.optString("name")
        val callsign = peer.optString("callsign")
        val age = peer.optDouble("age_s", 0.0)

        // SNR decides whether this link will still be there in a minute, so it
        // gets a column of its own instead of being fourth in a run-on
        // sentence. The bar carries the same state as the number, so the row
        // reads at arm's length without parsing digits.
        val snr = if (connected && !peer.isNull("snr")) peer.optDouble("snr") else null
        val linkState = when {
            !connected -> STATE_DOWN
            snr == null -> STATE_UP
            else -> levelForSignal(snr, SNR_WARN, SNR_BAD)
        }

        val outer = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(8), 0, dp(8))
        }
        outer.addView(View(this).apply {
            background = rounded(inkFor(linkState), 2)
            layoutParams = LinearLayout.LayoutParams(dp(4), dp(30))
                .apply { marginEnd = dp(10) }
        })

        val row = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
        }

        val header = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        header.addView(TextView(this).apply {
            // The device's own name, which exists whether or not that node is
            // running ATAK. Falls back to the node id only if an older peer
            // isn't advertising one.
            text = if (name.isEmpty()) nodeId else name
            textSize = 17f
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(if (connected) Ui.onSurface(this@MainActivity) else COLOR_IDLE)
        })
        if (callsign.isNotEmpty()) {
            header.addView(TextView(this).apply {
                text = "  [$callsign]"
                textSize = 14f
                setTextColor(COLOR_IDLE)
            })
        }
        row.addView(header)

        // Signal is only meaningful for a peer we can currently hear; showing
        // the last-known value next to a DISCONNECTED node reads as if the
        // link were fine.
        val detail = StringBuilder()
        // Not "no beacon" any more: since milestone 6 step 2 the beacon stays
        // quiet whenever other traffic is already proving the link, so silence
        // here means nothing at all has been heard, not that a probe is missing.
        detail.append(if (connected) "connected" else "not heard")
        detail.append("  ·  ")
        detail.append(if (age < 1) "just now" else "%.0fs ago".format(age))
        // RSSI stays in the line; SNR has moved to its own column on the right.
        if (connected && !peer.isNull("rssi")) {
            detail.append("  ·  ").append("%d dBm".format(peer.optInt("rssi")))
        }
        // Loss, off the mesh sequence rather than the beacon's: it counts every
        // frame, so this is the whole link's loss rate and not the probes'.
        val heard = peer.optInt("heard")
        val lost = peer.optInt("lost")
        if (heard + lost > 0 && lost > 0) {
            detail.append("  ·  ")
                .append("%d%% lost".format(100 * lost / (heard + lost)))
        }
        if (name.isNotEmpty()) detail.append("  ·  ").append(nodeId)

        row.addView(line(detail.toString(), COLOR_IDLE))
        outer.addView(row)

        if (snr != null) {
            val signal = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                gravity = Gravity.CENTER_HORIZONTAL
                setPadding(dp(8), 0, 0, 0)
            }
            signal.addView(TextView(this).apply {
                text = "%.1f".format(snr)
                textSize = 15f
                setTypeface(typeface, Typeface.BOLD)
                setTextColor(inkFor(linkState))
            })
            signal.addView(TextView(this).apply {
                text = "SNR"
                textSize = 12f
                setTextColor(COLOR_IDLE)
            })
            outer.addView(signal)
        }
        return outer
    }

    private fun dot(label: String, value: String, up: Boolean): View {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(2), 0, dp(2))
        }
        row.addView(TextView(this).apply {
            text = if (up) "●" else "○"
            setTextColor(if (up) COLOR_UP else COLOR_DOWN)
            textSize = 14f
            setPadding(0, 0, dp(10), 0)
        })
        row.addView(TextView(this).apply {
            text = "$label: $value"
            textSize = 14f
            setTextColor(if (up) Ui.onSurface(this@MainActivity) else COLOR_DOWN)
        })
        return row
    }

    /** Higher is worse: airtime, channel load. */
    private fun levelFor(value: Double, warn: Double, bad: Double) = when {
        value >= bad -> STATE_DOWN
        value >= warn -> STATE_WARN
        else -> STATE_UP
    }

    /** Higher is better: SNR. */
    private fun levelForSignal(value: Double, warn: Double, bad: Double) = when {
        value <= bad -> STATE_DOWN
        value <= warn -> STATE_WARN
        else -> STATE_UP
    }

    private fun inkFor(state: Int) = when (state) {
        STATE_UP -> COLOR_UP
        STATE_WARN -> COLOR_WARN
        else -> COLOR_DOWN
    }

    private fun tintFor(state: Int) = when (state) {
        STATE_UP -> TINT_UP
        STATE_WARN -> TINT_WARN
        else -> TINT_DOWN
    }

    private fun rounded(fill: Int, radius: Int = 8) = GradientDrawable().apply {
        shape = GradientDrawable.RECTANGLE
        cornerRadius = dp(radius).toFloat()
        setColor(fill)
    }

    /**
     * One of the three words that answer "is this working" without reading
     * anything else. Colour is never the only signal -- the label changes too,
     * so it survives sunlight and colour blindness.
     */
    /**
     * Rename this phone. The box starts as the name in use, and the line under
     * it previews what teammates will see (the name, then the node id).
     * Clearing it, or "Use the phone's name", goes back to the make and model.
     */
    private fun showRenameDialog(nodeId: String) {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(8), dp(24), 0)
        }
        val field = EditText(this).apply {
            setText(NodeName.effective(this@MainActivity))
            setSelection(text.length)
            hint = NodeName.deviceDefault()
            setSingleLine()
            filters = arrayOf(android.text.InputFilter.LengthFilter(NodeName.MAX_CHARS))
            contentDescription = "Phone name"
        }
        val preview = TextView(this).apply {
            textSize = 13f
            setTextColor(Ui.onSurfaceVariant(this@MainActivity))
            setPadding(0, dp(8), 0, 0)
        }
        fun refreshPreview() {
            val typed = field.text.toString().ifBlank { NodeName.deviceDefault() }
            preview.text = "Teammates see: " + NodeName.preview(typed, nodeId)
        }
        field.addTextChangedListener(object : android.text.TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
            override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
            override fun afterTextChanged(s: android.text.Editable?) = refreshPreview()
        })
        refreshPreview()
        box.addView(field)
        box.addView(preview)
        fun commit(typed: String) {
            NodeName.save(this, typed)
            Thread {
                NodeName.applyToBridge(this)
                runOnUiThread {
                    Toast.makeText(this, "Named: " + NodeName.effective(this),
                        Toast.LENGTH_SHORT).show()
                }
            }.start()
        }
        MaterialAlertDialogBuilder(this)
            .setTitle("Rename this phone")
            .setMessage("Teammates see this name with the node ID after it.")
            .setView(box)
            .setNegativeButton("Cancel", null)
            .setNeutralButton("Use the phone's name") { _, _ -> commit("") }
            .setPositiveButton("Save") { _, _ -> commit(field.text.toString()) }
            .show()
    }

    // -- the verdict card (HomeVerdict) --------------------------------------

    private val usbManager by lazy { getSystemService(Context.USB_SERVICE) as UsbManager }

    /** What Android says about the attached USB radio, for the fix card. */
    private fun usbRadioState(): HomeVerdict.Usb {
        val driver = UsbSerialProber.getDefaultProber().findAllDrivers(usbManager).firstOrNull()
            ?: return HomeVerdict.Usb.NONE_ATTACHED
        return when {
            UsbSerialBridgeService.awaitingPermissionFor != null -> HomeVerdict.Usb.WAITING_FOR_PROMPT
            !usbManager.hasPermission(driver.device) -> HomeVerdict.Usb.NEEDS_PERMISSION
            else -> HomeVerdict.Usb.READY
        }
    }

    private fun buildVerdictCard(
        status: JSONObject, rnodeUp: Boolean, atakUp: Boolean, peerCount: Int,
        activeLink: String, fmState: String?,
    ): View {
        val mesh = status.optJSONObject("mesh")
        val link = when {
            RadioLink.isFm(this) -> HomeVerdict.Link.FM
            RadioLink.isBluetooth(this) -> HomeVerdict.Link.BLUETOOTH
            else -> HomeVerdict.Link.USB
        }
        val verdict = HomeVerdict.compute(HomeVerdict.Inputs(
            link = link,
            usb = if (link == HomeVerdict.Link.USB) usbRadioState() else HomeVerdict.Usb.READY,
            radioUp = rnodeUp,
            atakUp = atakUp,
            peerCount = peerCount,
            activeLink = activeLink,
            fmState = fmState,
            hasKey = status.optBoolean("encrypted", false),
            keyMismatch = (mesh?.optInt("since_accept", 0) ?: 0) >= MISMATCH_FRAMES,
            keyFingerprint = status.optString("key"),
            peerNeedsUpdate = (mesh?.optInt("wrong_version", 0) ?: 0) > 0,
            txStopped = status.optString("tx_stopped").removePrefix("TRANSMIT STOPPED: "),
        ))
        return verdictCardView(verdict)
    }

    private fun verdictCardView(v: HomeVerdict.Verdict): View {
        val (tint, ink) = when (v.level) {
            HomeVerdict.Level.GOOD -> TINT_UP to COLOR_UP
            HomeVerdict.Level.WARN -> TINT_WARN to COLOR_WARN
            HomeVerdict.Level.BAD -> TINT_DOWN to COLOR_DOWN
            HomeVerdict.Level.IDLE -> TINT_TILE to COLOR_IDLE
        }
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, WRAP).apply { bottomMargin = dp(10) }
        }
        box.addView(LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = rounded(tint, 16)
            setPadding(dp(16), dp(14), dp(16), dp(14))
            addView(TextView(this@MainActivity).apply {
                text = v.title
                textSize = 20f
                setTypeface(typeface, Typeface.BOLD)
                setTextColor(ink)
            })
            addView(TextView(this@MainActivity).apply {
                text = v.subtitle
                textSize = 14f
                setTextColor(Ui.onSurface(this@MainActivity))
                setPadding(0, dp(2), 0, 0)
            })
        })
        v.fix?.let { box.addView(fixCardView(it)) }
        return box
    }

    private fun fixCardView(fix: HomeVerdict.Fix): View {
        val matchWidth = LinearLayout.LayoutParams.MATCH_PARENT
        return LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = rounded(TINT_TILE, 16)
            setPadding(dp(16), dp(14), dp(16), dp(14))
            layoutParams = LinearLayout.LayoutParams(matchWidth, WRAP).apply { topMargin = dp(8) }
            addView(TextView(this@MainActivity).apply {
                text = fix.title
                textSize = 16f
                setTypeface(typeface, Typeface.BOLD)
                setTextColor(Ui.onSurface(this@MainActivity))
            })
            fix.steps.forEachIndexed { index, step ->
                addView(TextView(this@MainActivity).apply {
                    text = if (fix.steps.size == 1) step else "${index + 1}. $step"
                    textSize = 14f
                    setTextColor(Ui.onSurface(this@MainActivity))
                    setPadding(0, dp(6), 0, 0)
                })
            }
            fun button(b: HomeVerdict.Button, primary: Boolean) {
                val view = if (primary) Ui.filled(this@MainActivity, b.label)
                           else Ui.outlined(this@MainActivity, b.label)
                view.layoutParams = LinearLayout.LayoutParams(matchWidth, WRAP)
                    .apply { topMargin = dp(10) }
                view.setOnClickListener { runFixAction(b.action) }
                addView(view)
            }
            fix.primary?.let { button(it, primary = true) }
            // A lone secondary reads as the main choice.
            fix.secondary?.let { button(it, primary = fix.primary == null) }
            fix.hint?.let {
                addView(TextView(this@MainActivity).apply {
                    text = it
                    textSize = 12f
                    setTextColor(COLOR_IDLE)
                    setPadding(0, dp(8), 0, 0)
                })
            }
        }
    }

    private fun runFixAction(action: HomeVerdict.Action) {
        when (action) {
            HomeVerdict.Action.ALLOW_USB -> UsbSerialBridgeService.askForAccess()
            HomeVerdict.Action.OPEN_RADIO_LINK -> showRadioLinkDialog()
            HomeVerdict.Action.SCAN_TEAM_QR -> shareUi.scanQr()
            HomeVerdict.Action.OPEN_NETWORK_SETTINGS -> showNetworkSettings()
        }
    }

    private fun pill(text: String, state: Int): View = TextView(this).apply {
        this.text = text
        textSize = 12f
        setTypeface(typeface, Typeface.BOLD)
        gravity = Gravity.CENTER
        setTextColor(inkFor(state))
        background = rounded(tintFor(state), 6)
        setPadding(dp(4), dp(7), dp(4), dp(7))
        layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
            .apply { marginEnd = dp(6) }
    }

    /**
     * A number worth glancing at, sized and coloured so that glancing is
     * enough. The label stays small and grey; the value carries the state.
     */
    private fun tile(label: String, value: String, state: Int): View {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = rounded(TINT_TILE)
            setPadding(dp(11), dp(9), dp(11), dp(9))
            layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
                .apply { marginEnd = dp(6); bottomMargin = dp(6) }
        }
        box.addView(TextView(this).apply {
            text = label
            textSize = 12f
            setTextColor(COLOR_IDLE)
        })
        box.addView(TextView(this).apply {
            text = value
            textSize = 20f
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(inkFor(state))
        })
        return box
    }

    private fun tileRow(vararg tiles: View): View =
        LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            tiles.forEach { addView(it) }
        }

    private fun line(text: String, color: Int) = TextView(this).apply {
        this.text = text
        textSize = 13f
        setTextColor(color)
        setPadding(dp(24), dp(1), 0, dp(1))
    }

    private fun dp(value: Int) = (value * resources.displayMetrics.density).toInt()

    /** Whole KB/MB -- this is a glanceable "is it growing?", not a metric. */
    private fun formatBytes(bytes: Long) = when {
        bytes >= 1024L * 1024L -> "%.1f MB".format(bytes / (1024.0 * 1024.0))
        bytes >= 1024L -> "%d KB".format(bytes / 1024L)
        else -> "$bytes B"
    }
}
