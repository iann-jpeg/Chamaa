document.addEventListener("DOMContentLoaded", () => {
    const button = document.querySelector(".menu-button");
    const sidebar = document.querySelector(".sidebar");
    const main = document.querySelector(".member-main");
    if (button && sidebar && main) {
        button.addEventListener("click", () => {
            const open = sidebar.classList.toggle("open");
            main.classList.toggle("overlay-open", open);
            button.setAttribute("aria-expanded", String(open));
        });
        sidebar.querySelectorAll("a").forEach((link) => link.addEventListener("click", () => {
            sidebar.classList.remove("open");
            main.classList.remove("overlay-open");
            button.setAttribute("aria-expanded", "false");
        }));
    }

    const paymentDialog = document.querySelector("#mpesa-payment-dialog");
    if (!paymentDialog) return;

    const paymentForm = paymentDialog.querySelector(".mpesa-pay-form");
    const phoneInput = paymentForm.querySelector("[name=phone]");
    const amountInput = paymentForm.querySelector("[name=amount]");
    const contributionInput = paymentForm.querySelector("[name=contribution]");
    const feedback = paymentForm.querySelector(".mpesa-feedback");
    const submitButton = paymentForm.querySelector(".mpesa-dialog-submit");

    document.querySelectorAll(".mpesa-open-dialog").forEach((button) => {
        button.addEventListener("click", () => {
            if (paymentForm.dataset.pending === "true") {
                feedback.textContent = "A payment is still awaiting M-Pesa confirmation. Wait for its result before starting another payment.";
                paymentDialog.showModal();
                return;
            }
            contributionInput.value = button.dataset.contribution;
            paymentDialog.querySelector("[data-payment-product]").textContent = button.dataset.product;
            paymentDialog.querySelector("[data-payment-outstanding]").textContent = button.dataset.outstanding;
            phoneInput.value = button.dataset.phone || "";
            amountInput.max = button.dataset.outstanding;
            amountInput.value = button.dataset.outstanding;
            feedback.textContent = "";
            submitButton.disabled = false;
            submitButton.textContent = "Send STK prompt";
            paymentDialog.showModal();
        });
    });

    paymentDialog.querySelectorAll(".mpesa-dialog-close, .mpesa-dialog-cancel").forEach((button) => {
        button.addEventListener("click", () => paymentDialog.close());
    });

    paymentForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!paymentForm.reportValidity()) return;

        submitButton.disabled = true;
        submitButton.textContent = "Sending prompt...";
        feedback.textContent = "Requesting the M-Pesa prompt. No payment is taken until you approve it on your phone.";

        try {
            const response = await fetch(paymentForm.action, {
                method: "POST",
                headers: {"X-CSRFToken": paymentForm.querySelector("[name=csrfmiddlewaretoken]").value},
                body: new FormData(paymentForm),
            });
            const data = await response.json();
            if (!response.ok) {
                throw new Error(data.error || "Unable to start M-Pesa payment.");
            }

            paymentForm.dataset.pending = "true";
            feedback.textContent = `STK prompt requested for KES ${amountInput.value} on ${phoneInput.value}. Approve or cancel it on that phone; CHAMAA will update this status after Safaricom responds.`;
            const statusUrl = `${paymentForm.dataset.statusUrl}${data.id}/`;
            let attempts = 0;
            const poll = window.setInterval(async () => {
                attempts += 1;
                try {
                    const statusResponse = await fetch(statusUrl);
                    if (!statusResponse.ok) return;
                    const status = await statusResponse.json();
                    if (status.status !== "pending") {
                        window.clearInterval(poll);
                        paymentForm.dataset.pending = "false";
                        submitButton.disabled = false;
                        submitButton.textContent = "Send STK prompt";
                        feedback.textContent =
                            status.status === "success"
                                ? `Payment successful${status.mpesa_receipt ? `. Receipt: ${status.mpesa_receipt}` : "."}`
                                : status.result_description || "Payment was not completed. You can review the details and try again.";
                        if (status.status === "success") window.setTimeout(() => window.location.reload(), 1800);
                    } else if (attempts >= 60) {
                        window.clearInterval(poll);
                        feedback.textContent = "Payment is still pending. Do not send another prompt yet; refresh later to check for Safaricom confirmation.";
                    }
                } catch (error) {
                    if (attempts >= 60) {
                        window.clearInterval(poll);
                        feedback.textContent = "The payment status could not be confirmed yet. Do not send another prompt; refresh later to check again.";
                    }
                }
            }, 3000);
        } catch (error) {
            submitButton.disabled = false;
            submitButton.textContent = "Send STK prompt";
            feedback.textContent = error.message;
        }
    });
});
