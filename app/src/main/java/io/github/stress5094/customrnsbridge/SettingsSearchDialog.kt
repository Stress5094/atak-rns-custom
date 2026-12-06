package io.github.stress5094.customrnsbridge

import android.app.Activity
import android.content.Context
import android.graphics.Typeface
import android.text.Editable
import android.text.Spannable
import android.text.SpannableString
import android.text.TextWatcher
import android.text.style.BackgroundColorSpan
import android.text.style.StyleSpan
import android.view.View
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AlertDialog
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.google.android.material.textfield.TextInputEditText
import com.google.android.material.textfield.TextInputLayout

/**
 * The search box, in the shape of Word's Navigation pane: type a word, see
 * every setting that matches with where it lives, tap one to open it.
 *
 * The query and the result list are kept on one screen on purpose. A search
 * that opened one dedicated "results screen" would make "no, the other
 * frequency" a trip back and a retype; here the list stays in front of the
 * keyboard and narrows as the word is typed.
 *
 * The matching is SettingsSearch's; this class only draws and hands the
 * chosen entry back to the activity.
 */
class SettingsSearchDialog(
    private val activity: Activity,
    private val onPick: (SettingsSearch.Hit) -> Unit,
) {
    private lateinit var dialog: AlertDialog
    private lateinit var field: TextInputEditText

    fun show() {
        val root = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(4), dp(20), 0)
        }

        val inputLayout = TextInputLayout(activity).apply {
            hint = "Find a setting"
            endIconMode = TextInputLayout.END_ICON_CLEAR_TEXT
            boxBackgroundMode = TextInputLayout.BOX_BACKGROUND_OUTLINE
        }
        field = TextInputEditText(inputLayout.context).apply {
            maxLines = 1
            inputType = android.text.InputType.TYPE_CLASS_TEXT
            imeOptions = EditorInfo.IME_ACTION_SEARCH
            hint = "frequency, PIN, Bluetooth…"
        }
        inputLayout.addView(field)
        root.addView(inputLayout)

        val count = TextView(activity).apply {
            textSize = 12f
            setTextColor(Ui.onSurfaceVariant(activity))
            setPadding(dp(4), dp(8), 0, dp(4))
        }
        root.addView(count)

        val results = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
        }
        val scroll = ScrollView(activity).apply {
            addView(results)
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                (activity.resources.displayMetrics.heightPixels * 0.55f).toInt()
                    .coerceAtMost(dp(520))
            )
        }
        root.addView(scroll)

        fun render(query: String) {
            results.removeAllViews()
            val hits = SettingsSearch.search(query)
            count.text = when {
                query.isBlank() -> "${hits.size} settings"
                hits.isEmpty() -> "No matches"
                hits.size == 1 -> "1 match"
                else -> "${hits.size} matches"
            }
            if (hits.isEmpty()) {
                results.addView(TextView(activity).apply {
                    text = "Nothing matches “$query”. Try a shorter word, or a " +
                        "word that would be on the screen (frequency, PIN, Bluetooth)."
                    textSize = 13f
                    setTextColor(Ui.onSurfaceVariant(activity))
                    setPadding(dp(8), dp(12), dp(8), dp(12))
                })
                return
            }
            hits.forEach { hit -> results.addView(row(hit, query)) }
        }

        field.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {}
            override fun afterTextChanged(s: Editable?) = render(s?.toString().orEmpty())
        })
        field.setOnEditorActionListener { _, actionId, _ ->
            if (actionId != EditorInfo.IME_ACTION_SEARCH) return@setOnEditorActionListener false
            val first = SettingsSearch.search(field.text?.toString().orEmpty()).firstOrNull()
                ?: return@setOnEditorActionListener false
            open(first)
            true
        }

        dialog = MaterialAlertDialogBuilder(activity)
            .setTitle("Search settings")
            .setView(root)
            .setNegativeButton("Close", null)
            .create()
        dialog.setOnShowListener {
            field.requestFocus()
            dialog.window?.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_VISIBLE)
        }
        render("")
        dialog.show()
    }

    private fun row(hit: SettingsSearch.Hit, query: String): View {
        val box = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(10), dp(10), dp(10), dp(10))
            isClickable = true
            isFocusable = true
            setOnClickListener { open(hit) }
        }
        box.addView(TextView(activity).apply {
            text = highlight(hit.title, query)
            textSize = 15f
            setTypeface(typeface, Typeface.BOLD)
        })
        box.addView(TextView(activity).apply {
            text = highlight(hit.where, query)
            textSize = 12f
            setTextColor(Ui.onSurfaceVariant(activity))
            setPadding(0, dp(1), 0, 0)
        })
        box.addView(TextView(activity).apply {
            text = highlight(hit.summary, query)
            textSize = 12f
            setTextColor(Ui.onSurfaceVariant(activity))
            setPadding(0, dp(2), 0, 0)
        })
        // A thin rule, so a long list reads as separate settings rather than
        // one paragraph. Same colour as the theme's outline variant.
        box.addView(View(activity).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(1)).apply { topMargin = dp(10) }
            setBackgroundColor(Ui.res(activity, R.color.md_outline_variant))
        })
        return box
    }

    private fun open(hit: SettingsSearch.Hit) {
        hideKeyboard()
        dialog.dismiss()
        onPick(hit)
    }

    /**
     * Mark the search words in a result. Word highlights the match; without
     * this a long description makes it hard to see why it was returned.
     */
    private fun highlight(text: String, query: String): CharSequence {
        val words = query.trim().split(Regex("\\s+")).filter { it.isNotEmpty() }
        if (words.isEmpty()) return text
        val span = SpannableString(text)
        val lower = text.lowercase()
        for (word in words) {
            val w = word.lowercase()
            var at = lower.indexOf(w)
            while (at >= 0) {
                span.setSpan(
                    BackgroundColorSpan(Ui.res(activity, R.color.status_warn_container)),
                    at, at + w.length, Spannable.SPAN_EXCLUSIVE_EXCLUSIVE)
                span.setSpan(
                    StyleSpan(Typeface.BOLD), at, at + w.length,
                    Spannable.SPAN_EXCLUSIVE_EXCLUSIVE)
                at = lower.indexOf(w, at + w.length)
            }
        }
        return span
    }

    private fun hideKeyboard() {
        val imm = activity.getSystemService(Context.INPUT_METHOD_SERVICE) as? InputMethodManager
        imm?.hideSoftInputFromWindow(field.windowToken, 0)
    }

    private fun dp(value: Int) = (value * activity.resources.displayMetrics.density).toInt()
}
