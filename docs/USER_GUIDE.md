# User guide

The photos in this guide are drawings made for the purpose.

| Page | What happens there | Who usually does it |
|---|---|---|
| [1. Scan](#1-scan) | Scan, crop and colour-correct | The person with the scanner |
| [2. Review](#2-review) | Add date, place, people and description | The person who remembers |
| [3. Upload](#3-upload) | Send the photos to Immich | The person with the scanner |
| [4. Settings](#4-settings) | Language, default colours, default tags | Once |

Two people can work at the same time: one scans while the other reviews. Open the address printed by the installer, for example `http://192.168.1.20:8090`, on any computer on your home network, and log in with the password. Everyone uses the same password.

**Only here to add names and dates?** Go straight to [2. Review](#2-review).

## 1. Scan

![The Scan page with three photos found on one scan](scan.jpg)

1. Choose the **scanner** and the **resolution**. Both are remembered until you choose something else. 600 DPI is a good choice for ordinary prints.
2. Put one or more photos on the glass, about 1 cm apart. They do not have to be straight.
3. Press **Scan**. Each photo gets a numbered frame.

You can start the next scan right away. Finished scans wait under **Not prepared**.

### Adjust the frames

Click a frame to select it.

| To | Do this |
|---|---|
| Move or resize | Drag the frame or its handles |
| Rotate a little | Drag the round handle, or press **Straighten** |
| Turn the photo upright | **Left**, **Right** or **180°**. The thick orange line shows which side is up |
| Remove the white paper border | **Trim border** |
| Divide a frame that covers two photos | **Split vertically** or **Split horizontally** |
| Join pieces of one photo | Select them with Ctrl or Shift, and press **Merge** |
| Start again | **Find photos again** |

Everything can be undone with Ctrl+Z (⌘Z on a Mac) or the arrows at the top left.

If a slanted frame reaches past the edge of the scan, the corners have no picture. They become white or black, and **Trim empty corners** removes them.

### Adjust the colours

![The large image while the colours are adjusted](colours.jpg)

The photo is shown large while you drag a slider. **Show large image** keeps it open, and you can zoom with the mouse wheel.

Start with **Auto**. It removes fading and colour casts. 50 to 80 is often best, and less for sunsets and candlelight, which are supposed to have a colour.

- **Apply to whole scan** uses the same colours on the other photos.
- **Save as default** uses them for new scans.

The original scan is never changed.

### Slides and film

If your scanner has a light in the lid, choose **Slides and film** under **Source**. Take the white sheet out of the lid and use the film holder.

1. Press **Preview**. The slides are found and get a frame each. Move the frames, turn the photos and adjust the colours now if you like.
2. Choose the resolution at the top. The list shows how much disk space the frames will take up.
3. Press **Scan frames**. Only the frames are scanned in high resolution, and the photos go straight to review.

- **Resolution:** flatbed scanners rarely show as much detail as the number promises. *4800 DPI, saved as 2400* keeps nearly everything a typical flatbed can see, in a quarter of the space.
- **Remove dust** uses an extra pass with infrared light, if the scanner has it. It works with most colour slides, but not with Kodachrome and black-and-white film. The original keeps its dust, so you can turn it off again: take the scan back to preparation, and clear **Remove dust**.
- **Brighten the film** is for scanners that deliver film very dark. Turn it off before the preview if your slides become too light.
- Negatives can be scanned, but are not turned into positives.

Photos on the glass work the same way above 1200 DPI: first a preview, then only the frames.

### Batches

![A batch with date, place and tags that new scans will get](batch.jpg)

Are you scanning a whole album? Create a **batch** with what the photos have in common, such as year, place and Immich album. Every new scan in the batch gets those values, and they can still be changed on each photo.

### Finish

Press **Send to review**. Crop and colours are now locked, so the next person can concentrate on the content.

## 2. Review

This page shows one photo at a time. Fill in what you know, and skip the rest. Everything is saved by itself.

![A reviewed photo with names, date, place and description](review.jpg)

### When

Write the **year**. Choose a month and a day if you know them. Tick **Approx.** if you are not sure, or press **Unknown** if you have no idea.

The dates used most recently are shown as buttons at the top.

### What

Write a **description** if there is something to tell. You do not need to write the date, because it is added automatically: *July 1984. In front of the house, just after it was painted.*

### Where

Choose a **place** from the list, or press **New place**. Search for the address or click on the map, and give the place a name you would use yourself, such as "Grandma's house".

### Who

![Naming a face](people.jpg)

Faces are marked with a dashed box.

1. **Click the face.**
2. **Type the first letters** of the name, and choose the person. If they are not on the list, choose **Create**.
3. The next face without a name opens by itself.

| If | Do this |
|---|---|
| A face was not found | Drag a box around it with the mouse |
| A box is not a face, or is someone you do not know | Leave it, or choose **Remove box** |
| Someone is there but cannot be seen clearly | Add the name under **People**, where it says **Add without a box** |

### Look closer

Turn the mouse wheel over the photo, pinch on a touch screen, or use the buttons at the bottom left. **1:1** shows every detail of the scan, and **Fit** shows the whole photo again. Double-clicking switches between the two.

While the photo is zoomed in, dragging moves it. You can still click a face to name it. To add a box around a face that was not found, press **Mark a face** first, or hold down Shift.

### Fields marked "Required"

The person in charge can decide that some fields have to be filled in. *Approve and next* then points out what is missing.

Do you not know the answer? If there is a button such as **Unknown place**, press it. That counts as an answer, so you can move on, and it shows that the field was not just forgotten.

### Tags and album

**Tags** are optional keywords, such as *Holiday*. A slash makes a sub-tag: *Holiday/Italy*. **Album in Immich** puts the photo in that album.

### Next photo

Press **Approve and next**. Reviewed photos get a green tick and can still be edited: choose **All photos** at the top left.

| Key | Does |
|---|---|
| Ctrl+Enter | Approve and next |
| ← → | Previous or next photo |
| R | Rotate |
| P | Name the next face |
| + and − | Zoom in and out |
| 1 and 0 | 1:1, and the whole photo |

Is the crop wrong? **Edit crop** sends the whole scan back to the Scan page. What you have written is kept.

If a photo **looks like one you already have**, both are shown. Choose **Delete this one** or **Keep both**.

## 3. Upload

![The Upload page with two photos selected and one already uploaded](upload.jpg)

1. Press **Select all ready** to choose every reviewed photo that has not been uploaded, or tick them one by one.
2. Add **tags for this upload** if you want to be able to find them again. `Photoscan/{date}` becomes, for example, `Photoscan/2026-12-31`.
3. Press **Upload**.

| Status | Means |
|---|---|
| Not uploaded | Only on this computer |
| Uploaded | In Immich, and up to date |
| Changed since upload | Edited here afterwards. Upload again to update Immich |
| Deleted in Immich | You have deleted it there |
| Failed | The reason is shown on the photo. Try again |

**Edit details** on a photo opens it on the Review page, also after it has been reviewed or uploaded. The browser's back button returns to Upload.

If you change the crop or colours of an uploaded photo, a new version replaces it, and the old one goes to Immich's trash. Albums and favourites are kept.

### Delete photos

Tick the photos and press **Delete selected**. They are deleted here only: photos that are already in Immich stay there. **Undo** is shown for a few seconds.

The original scan is kept, so the photo can be cropped again. To remove that too, choose the scan on the Scan page and press **Delete scan**. That cannot be undone, but it does not touch Immich either.

**Compare with Immich** checks whether uploaded photos and their tags are still there.

## 4. Settings

![The Settings page](settings.jpg)

- **Language of the app**, and **language of dates and tags in Immich**. The second decides whether Immich shows "July 1984" or "Juli 1984". Changing it marks uploaded photos as changed until you upload them again.
- **Required information:** what has to be filled in before a photo can be approved. Choose for date, place, people and description:
  - *Optional*
  - *Required*
  - *Required, or unknown*, which adds a button such as **Unknown place**. Pressing it is only noted here and nothing about the place is sent to Immich.

  From the start, only the date is required, and it may be unknown. Photos already approved stay approved, but if something required is removed from one of them, it has to be approved again.
- **Default colours for new scans.**
- **Empty corners:** white or black.
- **Direction of the scanner:** turn on *Turn 180°* if your scans are upside down.
- **The scanner's own processing**, if your scanner has it.
- **Default tags for upload.**
- **People:** people created here who are not in Immich yet can be renamed or deleted under *Only created here*. Once they are in Immich, change the name there and press *Fetch people again*. If someone you created here has the same name as a person in Immich, you choose here whether they are the same.

## Good advice

- **Start with the people who remember.** Send a small batch to review early, and scan the rest while they work.
- **Wipe the glass and the photos** with a soft, dry cloth. Dust is harder to remove afterwards.
- **Pale photos on a white lid** are found more easily with a sheet of black card behind them.
- **A little is better than nothing.** "Circa 1960" and one name are worth a lot in thirty years.
